"""Stop-loss manager for the two momentum strategies.

Runs independently of signal scanning. Every POLL seconds it
  1. reads the REAL positions and conditional orders from Binance Futures,
  2. reconciles them with its own state and with the scanners' state files
     (restart recovery: adopts positions it did not know, closes records of positions
     that no longer exist, removes stale orders),
  3. reads the CURRENT Spot price (one request) and advances the profit-lock ladder (lock = gain - 5%,
     moving every 1%) from the current % change versus entry (no candles, no take-profit target),
  4. replaces the resting stop (place new -> read back -> cancel old -> confirm one),
  5. applies the first-step "back beyond the breakout level" exit (LEVEL_EXIT mode).

Exchange = source of truth. The manager can be killed at any moment: stops rest on the
exchange, and the next instance rebuilds everything from it.

Run:  python stop_manager.py              (loop for MANAGER_RUN_SECONDS)
      python stop_manager.py --once       (single pass)
"""
import argparse
import json
import logging
import os
import signal
import sys
import tempfile
import time

import requests

import botlog
import futures_exec as fx
import gitsync
import market_data as md
import trail

try:
    import fcntl
except ImportError:                          # pragma: no cover
    fcntl = None

log = logging.getLogger("manager")

STATE_FILE = os.environ.get("MANAGER_STATE_FILE", "manager_state.json")

# the scanners' state files -> (side, Telegram tag used by that scanner)
import tg_msgs

LABELS = {"state.json": "Gainers", "state_short.json": "Gainers"}

STRATEGIES = {
    "state.json": ("long", ""),
    "state_short.json": ("short", ""),
}

# risk parameters, identical to the strategy files
MAX_LOSS_PCT = 0.05        # the initial stop (breakout candle low/high) is never looser than 5%
ATR_TRAIL = int(os.environ.get("ATR_TRAIL", "1"))   # 1 = ATR trailing stop (3 x ATR(14, 15m) from the best price, once 1% in profit); 0 = old profit ladder
LADDER_STEP = trail.LADDER_STEP
LOCK_AT = 5.0       # gain % where the stop starts locking profit
LOCK_OFFSET = 5.0   # lock = gain - 5 (+5% = breakeven, +6% = +1%, ...)
LOCK_CAP = trail.LOCK_CAP  # the lock stops rising at +95% (reached at +100% gain)
LEVEL_TF_MS = 15 * 60 * 1000

POLL = float(os.environ.get("POLL_SECONDS", "10"))
NO_TARGET = os.environ.get("USE_TARGET", "0") != "1"      # no take-profit orders
LEVEL_EXIT = os.environ.get("LEVEL_EXIT", "candle").strip().lower()
ADOPT_ORPHANS = os.environ.get("ADOPT_ORPHANS", "0") == "1"
FUTURES_FALLBACK = os.environ.get("FUTURES_PRICE_FALLBACK", "1") == "1"
CLOSED_KEEP_MS = 7 * 86400 * 1000


def p(x):
    return format(x, ".10f").rstrip("0").rstrip(".")


def now_ms():
    return int(time.time() * 1000)


# ===================================================================== state

def empty_state():
    return {"version": 1, "updated": 0, "trades": {}, "closed": {}}


def load_state(path=STATE_FILE):
    try:
        with open(path) as f:
            s = json.load(f)
        if not isinstance(s, dict):
            raise ValueError("not an object")
        s.setdefault("trades", {})
        s.setdefault("closed", {})
        return s
    except FileNotFoundError:
        return empty_state()
    except Exception as e:                    # noqa: BLE001
        bad = f"{path}.bad-{int(time.time())}"
        log.error("state file %s unreadable (%s): moved to %s, rebuilding from the exchange",
                  path, e, bad)
        try:
            os.replace(path, bad)
        except OSError:
            pass
        return empty_state()


def save_state(state, path=STATE_FILE):
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, separators=(",", ":"), sort_keys=True)
    os.replace(tmp, path)                     # atomic: never a half-written file


# ===================================================================== scanner metadata

def load_scanner_meta(use_git=None):
    """{symbol: {"file", "side", "trade"}} for live trades recorded by the scanners."""
    use_git = gitsync.enabled() if use_git is None else use_git
    remote = gitsync.read_remote(list(STRATEGIES)) if use_git else {}
    meta = {}
    for fname, (side, _tag) in STRATEGIES.items():
        txt = remote.get(fname)
        try:
            if txt is None:
                with open(fname) as f:
                    txt = f.read()
            d = json.loads(txt)
        except Exception:                     # noqa: BLE001
            continue
        for sym, t in (d.get("active") or {}).items():
            if not t.get("live"):
                continue
            old = meta.get(sym)
            if old and (old["trade"].get("opened") or 0) >= (t.get("opened") or 0):
                continue
            meta[sym] = {"file": fname, "side": t.get("side") or side, "trade": t}
    return meta


# ===================================================================== price feed

class PriceFeed:
    """Spot candles (futures price space). Futures-only symbols have no Spot pair; for
    them - and only them - the execution venue's own candles are used so the position
    is still protected (documented fallback, switch off with FUTURES_PRICE_FALLBACK=0)."""

    def __init__(self):
        self._warned = {}

    def candles(self, sym, interval, start_ms, limit=1000):
        """-> (rows, source). Raises md.SpotUnavailable if Spot cannot be reached."""
        try:
            return md.klines(sym, interval, limit=limit, start_ms=start_ms), "spot"
        except md.NoSpotPair as e:
            if not FUTURES_FALLBACK:
                raise
            if time.time() - self._warned.get(sym, 0) > 600:
                self._warned[sym] = time.time()
                log.warning("%s has no Spot pair (%s): using the execution venue's candles "
                            "to protect the open position", sym, e.reason)
            return fx.futures_klines(sym, interval, start_ms, limit), "futures"


# ===================================================================== manager

class StopManager:
    def __init__(self, state_path=STATE_FILE, meta_loader=None, feed=None, notifier=None,
                 pusher=None, clock=time.time, sleep=time.sleep):
        self.path = state_path
        self.state = load_state(state_path)
        self.meta_loader = meta_loader or load_scanner_meta
        self.feed = feed or PriceFeed()
        self.notify = notifier or telegram
        self.pusher = pusher
        self.clock, self.sleep = clock, sleep
        self.meta = {}
        self._meta_at = 0.0
        self.dirty = False
        self.cycles = 0
        self.errors = 0
        self._warned = {}
        self._last_stale = 0.0

    # ---- helpers
    @property
    def trades(self):
        return self.state["trades"]

    def _now_ms(self):
        return int(self.clock() * 1000)

    def _once(self, key, every=300.0):
        """True at most once per `every` seconds for this key (log de-duplication)."""
        t = self.clock()
        if t - self._warned.get(key, 0) >= every:
            self._warned[key] = t
            return True
        return False

    def mark_dirty(self):
        self.dirty = True
        self.state["updated"] = self._now_ms()
        if self.pusher:
            self.pusher.mark_dirty()

    def _refresh_meta(self, max_age=30.0):
        if self.clock() - self._meta_at < max_age:
            return
        try:
            self.meta = self.meta_loader()
        except Exception as e:                # noqa: BLE001
            log.warning("could not read scanner state files: %s", e)
        self._meta_at = self.clock()

    # ---- one pass
    def cycle(self):
        self.cycles += 1
        t0 = self.clock()
        pos = fx.positions()
        posmap = {x["symbol"]: x for x in pos}
        if not pos and not self.trades:
            self._maybe_cleanup(posmap, [])
            return {"positions": 0}
        orders = fx.open_algo_orders()
        self._reconcile(posmap, orders)
        prices = None
        if self.trades:
            try:
                prices = md.prices(list(self.trades), max_age=0)   # one Spot call, current prices
            except md.SpotUnavailable as e:
                self.errors += 1
                log.warning("Spot price request failed: %s", e)
        for sym in list(self.trades):
            if sym not in posmap:
                continue
            try:
                self._manage(sym, self.trades[sym], posmap[sym], orders, prices)
            except Exception as e:            # noqa: BLE001
                self.errors += 1
                log.exception("manage %s failed: %s", sym, e)
        self._maybe_cleanup(posmap, orders)
        self._prune_closed()
        self._save()
        log.debug("cycle %d: %d positions %d trades %.2fs", self.cycles, len(pos),
                  len(self.trades), self.clock() - t0)
        return {"positions": len(pos)}

    def _save(self):
        if self.dirty:
            save_state(self.state, self.path)
            self.dirty = False
        if self.pusher:
            self.pusher.maybe_push()

    # ---- reconcile with the exchange
    def _reconcile(self, posmap, orders):
        for sym, ps in posmap.items():
            tr = self.trades.get(sym)
            if tr and tr["side"] != ps["side"]:
                log.warning("RECONCILE %s: record says %s but the exchange position is %s;"
                            " dropping the old record", sym, tr["side"], ps["side"])
                self._finish(sym, tr, reason="position replaced by an opposite one")
                tr = None
            if tr is None:
                self._adopt(sym, ps, orders)
            else:
                if abs(tr.get("qty", 0) - ps["qty"]) > 1e-12:
                    log.info("RECONCILE %s: quantity %s -> %s", sym, tr.get("qty"), ps["qty"])
                    tr["qty"] = ps["qty"]
                    self.mark_dirty()
        for sym, tr in list(self.trades.items()):
            if sym in posmap:
                continue
            try:                              # confirm: one empty answer must not close a record
                if fx.position_open(sym, confirm=True):
                    continue
            except fx.ApiError as e:
                log.warning("RECONCILE %s: cannot confirm flat (%s), keeping record", sym, e)
                continue
            self._finish(sym, tr)

    def _adopt(self, sym, ps, orders):
        side = ps["side"]
        m = self.meta.get(sym)
        if not m or m["side"] != side:
            self._refresh_meta(max_age=60.0)
            m = self.meta.get(sym)
        if m and m["side"] != side:
            m = None
        mine = [o for o in orders if o["symbol"] == sym]
        if m:
            t = m["trade"]
            tr = {"strategy": m["file"], "side": side, "entry": ps["entry"] or t["entry"],
                  "ref_entry": t.get("ref_entry") or t["entry"], "qty": ps["qty"],
                  "step": int(t.get("step") or 0), "level": t.get("level"),
                  "tp_px": t.get("tp_px"), "opened": t.get("opened") or self._now_ms(),
                  "lvl_checked": t.get("last"), "t0": (t.get("live") or {}).get("t0"),
                  "best": None, "last_ms": None, "src": None, "stop": t.get("stop"),
                  "init_stop": t.get("init_stop"), "origin": "scanner",
                  "entry_type": t.get("entry_type"), "pattern": t.get("pattern"),
                  "pattern_kind": t.get("pattern_kind")}
            log.info("ADOPT %s %s from %s: entry=%s step=%s qty=%s", sym, side, m["file"],
                     p(tr["entry"]), tr["step"], tr["qty"])
        else:
            ours = any((o["client_id"] or "").startswith(fx.OUR_PREFIX) for o in mine)
            if not (ours or ADOPT_ORPHANS):
                if self._once(f"orphan:{sym}"):
                    log.warning("UNMANAGED position %s %s qty=%s (not in any scanner state, "
                                "no bot orders). Set ADOPT_ORPHANS=1 to manage it.",
                                sym, side, ps["qty"])
                return
            tr = {"strategy": None, "side": side, "entry": ps["entry"],
                  "ref_entry": ps["entry"], "qty": ps["qty"], "step": 0, "level": None,
                  "tp_px": None, "opened": self._now_ms(), "lvl_checked": None, "t0": None,
                  "best": None, "last_ms": None, "src": None, "stop": None,
                  "origin": "orphan"}
            log.warning("ADOPT ORPHAN %s %s qty=%s entry=%s (no scanner record)", sym, side,
                        ps["qty"], p(ps["entry"]))
        cur = fx.sl_orders(sym, side, orders)
        if cur:
            tr["stop"] = cur[0]["trigger"]
            tr["sl_id"] = cur[0]["algo_id"]
        self.state["trades"][sym] = tr
        self.mark_dirty()

    def _finish(self, sym, tr, reason=None):
        """The position is gone: clean up orders, report the real fills, record the event."""
        side = tr["side"]
        try:
            fx.cancel_all(sym)
        except Exception as e:                # noqa: BLE001
            log.warning("cleanup of %s orders failed: %s", sym, e)
        px, pnl = None, 0.0
        try:
            px, pnl = fx.realized_exit(sym, side, tr.get("t0") or tr.get("opened") or 0)
        except Exception as e:                # noqa: BLE001
            log.warning("could not read fills for %s: %s", sym, e)
        if px is None:
            px = tr.get("stop") or tr["entry"]
        msg = reason or tr.pop("pending_reason", None) or "CLOSED ON EXCHANGE (stop or target)"
        pct = trail.gain_pct(side, tr["entry"], px)
        tag = STRATEGIES.get(tr.get("strategy"), (None, ""))[1]
        word = "SHORT " if side == "short" else ""
        text = tg_msgs.closed(LABELS.get(tr.get("strategy"), ""), sym, side, msg, tr["entry"], px, pct, pnl, env=fx.ENV)
        chart.announce(text, ("closed", sym, side, tr["entry"], px, tr.get("opened")))
        self.state["closed"][f"{sym}|{tr.get('opened')}"] = {
            "sym": sym, "side": side, "msg": msg, "entry": tr["entry"], "exit": px,
            "pct": round(pct, 3), "pnl": round(pnl, 3), "opened": tr.get("opened"),
            "closed": self._now_ms(), "step": tr.get("step", 0), "notified": True,
            "type": tr.get("entry_type"), "pattern": tr.get("pattern"),
            "pattern_kind": tr.get("pattern_kind")}
        self.trades.pop(sym, None)
        self.mark_dirty()
        log.info("FINISHED %s %s: %s exit=%s pnl=%+.2f", sym, side, msg, p(px), pnl)

    def _maybe_cleanup(self, posmap, orders):
        """Conditional orders that belong to no position are inert but dangerous: they
        would hit the NEXT position on the symbol. Remove the ones that are ours."""
        if self.clock() - self._last_stale < 60:
            return
        self._last_stale = self.clock()
        if not orders and not posmap:
            try:
                orders = fx.open_algo_orders()
            except fx.ApiError:
                return
        known = {c["sym"] for c in self.state["closed"].values()}
        known |= set(self.meta) | set(self.trades)
        for sym in {o["symbol"] for o in orders} - set(posmap):
            mine = [o for o in orders if o["symbol"] == sym]
            if any((o["client_id"] or "").startswith(fx.OUR_PREFIX) for o in mine) or sym in known:
                log.warning("STALE ORDERS on %s (no position): cancelling %d order(s)",
                            sym, len(mine))
                fx.cancel_all(sym)

    def _prune_closed(self):
        cut = self._now_ms() - CLOSED_KEEP_MS
        old = [k for k, v in self.state["closed"].items() if v.get("closed", 0) < cut]
        for k in old:
            del self.state["closed"][k]
        if old:
            self.mark_dirty()

    # ---- per position
    def _atr_update(self, sym, tr, now):
        """ATR(14) of the closed 15m candles, recomputed when a new 15m candle closes."""
        bar = 900000
        last_closed = (now // bar) * bar - bar          # open time of the last closed 15m candle
        if tr.get("atr_bar") == last_closed:
            return
        try:
            rows, _ = self.feed.candles(sym, "15m", now - 60 * bar, limit=60)
        except Exception as e:  # noqa: BLE001 - keep the last ATR, try again next cycle
            if self._once(f"atr:{sym}", 120):
                log.warning("ATR for %s skipped: %s", sym, e)
            return
        closed = [r for r in rows if int(r[0]) <= last_closed]
        a = trail.atr(closed)
        if a is not None:
            tr["atr"], tr["atr_bar"] = a, last_closed
            self.mark_dirty()

    def _track_best(self, sym, tr, px):
        """Best price since entry from the current price (ATR trail)."""
        side = tr["side"]
        best = tr.get("best")
        best = px if best is None else (max(best, px) if side == "long" else min(best, px))
        if best != tr.get("best"):
            tr["best"] = best
            self.mark_dirty()

    def _atr_desired(self, tr):
        side, entry = tr["side"], tr["entry"]
        init = tr.get("init_stop")
        if tr.get("atr") is None:
            return trail.initial_stop(side, entry, MAX_LOSS_PCT, init)
        best = tr.get("best") or entry
        return trail.atr_stop(side, entry, best, tr["atr"], init, MAX_LOSS_PCT)

    def _manage(self, sym, tr, ps, orders, prices):
        side = tr["side"]
        if tr.get("pending_reason"):
            return                              # a close is in flight, wait for the flat position
        now = self._now_ms()
        px = self._current_price(sym, tr, ps, prices)
        if px is not None:
            self._level_exit(sym, tr, now, px)
            if tr.get("pending_reason"):
                return
            self._extreme_since_entry(sym, tr, now)
            if ATR_TRAIL:
                self._track_best(sym, tr, px)
            else:
                self._ladder(sym, tr, px)
        elif tr["step"] == 0:
            self._level_exit(sym, tr, now, None)
            if tr.get("pending_reason"):
                return
        if ATR_TRAIL:
            self._atr_update(sym, tr, now)
            desired = self._atr_desired(tr)
        else:
            desired = trail.desired_stop(side, tr["entry"], tr["step"], MAX_LOSS_PCT,
                                         init_stop=tr.get("init_stop"))
        res = fx.replace_stop(sym, side, desired, qty=ps["qty"], mark=ps["mark"] or None,
                              orders=orders)
        self._after_stop(sym, tr, res, desired)
        if NO_TARGET and res["status"] not in ("closed", "triggered"):
            fx.cancel_targets(sym, side, orders)      # this bot sets no take-profit

    def _current_price(self, sym, tr, ps, prices):
        """Latest price in futures price space: Spot, or - for Futures-only symbols
        that have no Spot pair - the execution venue's mark price. None if unknown."""
        if prices is None:                                    # Spot unreachable this cycle
            if self._once(f"spotdown:{sym}", 60):
                log.warning("SPOT UNAVAILABLE: ladder for %s not advanced this cycle; the "
                            "resting stop still protects the position", sym)
            return None
        if sym in prices:
            src, px = "spot", prices[sym]
        elif FUTURES_FALLBACK and ps.get("mark"):
            src, px = "futures", ps["mark"]
            if self._once(f"nospot:{sym}", 600):
                log.warning("%s has no Spot pair: using the execution venue's mark price to "
                            "protect the open position", sym)
        else:
            if self._once(f"nodata:{sym}", 60):
                log.error("NO PRICE for %s (no Spot pair, futures fallback off)", sym)
            return None
        if tr.get("src") != src:
            if tr.get("src"):
                log.warning("%s price source switched %s -> %s", sym, tr["src"], src)
            tr["src"] = src
            self.mark_dirty()
        return px

    def _ref(self, tr):
        return tr["entry"] if tr.get("src") == "futures" else tr.get("ref_entry") or tr["entry"]

    def _extreme_since_entry(self, sym, tr, now):
        """Highest high (long) / lowest low (short) since the trade opened, from 1m candles,
        so a spike between two 10 s polls still counts. Updates tr["best"]."""
        side = tr["side"]
        opened = int(tr.get("opened") or now)
        first_full = (opened // 60000 + 1) * 60000      # the entry minute holds pre-entry prices
        start = max(int(tr.get("hl_ms") or 0), first_full)
        if now < start:
            return
        try:
            rows, _ = self.feed.candles(sym, "1m", start, limit=1000)
        except (md.SpotUnavailable, md.NoSpotPair, fx.ApiError) as e:
            if self._once(f"hl:{sym}", 120):
                log.warning("high/low since entry for %s skipped: %s", sym, e)
            return
        best = tr.get("best")
        last = None
        for r in rows:
            if int(r[0]) < first_full:
                continue
            v = float(r[2]) if side == "long" else float(r[3])
            best = v if best is None else (max(best, v) if side == "long" else min(best, v))
            last = int(r[0])
        if last is not None:
            tr["hl_ms"] = last                          # the running minute is re-read next cycle
        if best != tr.get("best"):
            tr["best"] = best
            self.mark_dirty()

    def _ladder(self, sym, tr, px):
        """Ladder from the BEST price since entry: the highest % reached (long, from the
        high) or the lowest (short, from the low). No target."""
        side = tr["side"]
        best = tr.get("best")
        best = px if best is None else (max(best, px) if side == "long" else min(best, px))
        if best != tr.get("best"):
            tr["best"] = best
            self.mark_dirty()
        gain = trail.gain_pct(side, self._ref(tr), best)
        step = trail.ladder_step(gain)
        if step > tr["step"] and step >= LADDER_STEP:
            log.info("LADDER %s %s: %s %s = %+.2f%% from entry -> step %d",
                     sym, side, "high" if side == "long" else "low", p(best), gain, step)
            tr["step"] = step
            tr["notify_step"] = step
            self.mark_dirty()

    def _level_exit(self, sym, tr, now, px):
        """First step only: price back beyond the breakout/breakdown level.
        LEVEL_EXIT=candle (default, original rule: a CLOSED 15m candle), live (current
        price) or off. This is an exit rule, not part of the trailing ladder."""
        side, lvl = tr["side"], tr.get("level")
        if tr["step"] != 0 or not lvl or LEVEL_EXIT == "off":
            return
        where = "below breakout" if side == "long" else "above breakdown"
        if LEVEL_EXIT == "live":
            if px is not None and ((side == "long" and px < lvl) or (side == "short" and px > lvl)):
                log.info("LEVEL EXIT %s: price %s is back %s level %s", sym, p(px), where, p(lvl))
                fx.close_position(sym, side)
                tr["pending_reason"] = f"STOP: price back {where} level"
            return
        checked = tr.get("lvl_checked")
        if checked is None:
            tr["lvl_checked"] = (tr.get("opened") or now) // LEVEL_TF_MS * LEVEL_TF_MS
            self.mark_dirty()
            return
        if now < int(checked) + 2 * LEVEL_TF_MS:                # no newer candle has closed yet
            return
        try:
            rows, _ = self.feed.candles(sym, "15m", int(checked) + LEVEL_TF_MS, limit=50)
        except (md.SpotUnavailable, md.NoSpotPair, fx.ApiError) as e:
            if self._once(f"lvl:{sym}", 120):
                log.warning("level check for %s skipped: %s", sym, e)
            return
        for c in sorted(rows, key=lambda r: r[0]):
            if c[6] >= now:                                      # still running
                break
            tr["lvl_checked"] = int(c[0])
            self.mark_dirty()
            cl = float(c[4])
            if (side == "long" and cl < lvl) or (side == "short" and cl > lvl):
                log.info("LEVEL EXIT %s: 15m close %s is back %s level %s", sym, p(cl), where, p(lvl))
                fx.close_position(sym, side)
                tr["pending_reason"] = f"STOP: closed back {where} level"
                return

    def _after_stop(self, sym, tr, res, desired):
        st = res["status"]
        if st in ("moved", "clamped"):
            tr["stop"], tr["sl_id"] = res["stop"], res["sl_id"]
            tr["stop_fail"] = 0
            self.mark_dirty()
            if ATR_TRAIL and st == "moved":
                ref = tr.get("notified_stop", tr["entry"])
                if abs(res["stop"] - ref) / tr["entry"] >= 0.005:      # at most one message per 0.5% move
                    tr["notified_stop"] = res["stop"]
                    self.notify(f"{sym} {tr['side']}: trailing stop moved to {p(res['stop'])} "
                                f"({trail.atr_mult(tr['side'], tr['entry'], tr.get('best') or tr['entry']):g} ATR of {p(tr.get('atr') or 0)} from best {p(tr.get('best') or tr['entry'])})")
            step = tr.get("notify_step") or 0
            lock = trail.lock_pct(step)
            where = "breakeven (entry)" if lock == 0 else f"+{lock}%"
            word = "SHORT " if tr["side"] == "short" else ""
            tag = STRATEGIES.get(tr.get("strategy"), (None, ""))[1]
            extra = ""
            if st == "clamped":
                extra = (f"\nLadder level {p(desired)} is already through the market; "
                         f"resting the tightest legal stop instead and retrying")
            if step >= LADDER_STEP:
                self.notify(tg_msgs.sl_updated(LABELS.get(tr.get("strategy"), ""), sym, tr["side"], res["stop"], step))
            elif st == "moved" and tr.get("clamped_pending"):
                self.notify(tg_msgs.sl_updated(LABELS.get(tr.get("strategy"), ""), sym, tr["side"], res["stop"], step))
            tr["clamped_pending"] = st == "clamped"
            tr["notify_step"] = 0
        elif st == "unchanged":
            tr["notify_step"] = 0              # already at (or past) the ladder level
        elif st in ("deferred", "failed"):
            tr["stop_fail"] = tr.get("stop_fail", 0) + 1
            if tr["stop_fail"] in (3, 30, 300):
                self.notify(f"{sym}: stop update {st} {tr['stop_fail']} cycles in a row "
                            f"(wanted {p(desired)}, resting {p(res.get('stop') or 0)}). "
                            f"The existing stop still protects the position.")
        elif st == "closed":
            tr["pending_reason"] = "STOP: could not be placed, position closed"
            self.mark_dirty()

    # ---- main loop
    def run(self, max_seconds, poll=POLL, stop_flag=lambda: False):
        end = self.clock() + max_seconds
        fails, last_beat = 0, 0.0
        log.info("stop manager started: env=%s poll=%.0fs run=%.0fs policy=%s clamp=%.2f%% "
                 "trades_in_state=%d", fx.ENV, poll, max_seconds, fx.STOP_2021_POLICY,
                 fx.STOP_CLAMP_BUFFER_PCT, len(self.trades))
        self._refresh_meta(max_age=0)
        while self.clock() < end and not stop_flag():
            t0 = self.clock()
            try:
                self.cycle()
                if fails >= 5:
                    log.info("exchange reachable again after %d failed cycles", fails)
                    self.notify(f"Stop manager recovered after {fails} failed cycles.")
                fails = 0
            except Exception as e:            # noqa: BLE001
                fails += 1
                self.errors += 1
                geo = " (HTTP 451: this runner is region-blocked from the futures API)" \
                    if getattr(e, "geo", False) else ""
                log.error("cycle failed (%d in a row): %s%s", fails, e, geo)
                if fails == 6:
                    self.notify(f"Stop manager cannot reach Binance Futures: {e}. "
                                "Exchange-side stops still protect open positions.")
            if self.clock() - last_beat >= 60:
                last_beat = self.clock()
                log.info("heartbeat: cycles=%d errors=%d positions_managed=%d %s",
                         self.cycles, self.errors, len(self.trades),
                         {s: (t["step"], t.get("stop")) for s, t in self.trades.items()})
            self.sleep(max(0.0, poll - (self.clock() - t0)))
        log.info("stop manager stopping (cycles=%d errors=%d)", self.cycles, self.errors)
        if self.dirty:
            save_state(self.state, self.path)
        if self.pusher:
            self.pusher.flush()


# ===================================================================== telegram

import chart
import tg_dedupe


def telegram(text):
    if tg_dedupe.duplicate(text):
        print("Telegram: identical message sent recently, skipped", flush=True)
        return
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        log.info("telegram (not configured): %s", text.replace("\n", " | "))
        return
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": chat, "text": text[:4000]},
                          timeout=10)
        log.info("telegram %s", r.status_code)
    except Exception as e:                    # noqa: BLE001
        log.warning("telegram error: %s", e)


# ===================================================================== single instance

def _lock_path():
    d = os.environ.get("CS_LOCK_DIR") or os.path.join(tempfile.gettempdir(), "cs_locks")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "stop_manager.lock")


def acquire_lock(blocking=False):
    """Advisory lock: only one manager pass per machine. Returns the file or None."""
    if fcntl is None:                         # pragma: no cover
        return open(os.devnull)
    f = open(_lock_path(), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        return f
    except OSError:
        f.close()
        return None


def _gh(path):
    repo, token = os.environ.get("GITHUB_REPOSITORY"), \
        os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not (repo and token):
        return None
    r = requests.get(f"https://api.github.com/repos/{repo}/{path}", timeout=10, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    r.raise_for_status()
    return r.json()


def manager_runs_in_progress():
    """IDs of in-progress manager workflow runs, or None if GitHub cannot be asked."""
    wf = os.environ.get("MANAGER_WORKFLOW", "manager.yml")
    try:
        d = _gh(f"actions/workflows/{wf}/runs?status=in_progress&per_page=10")
        if d is None:
            return None
        return [r["id"] for r in d.get("workflow_runs", [])]
    except Exception as e:                    # noqa: BLE001
        log.warning("cannot ask GitHub about running managers: %s", e)
        return None


def manager_alive():
    """True/False if GitHub says a manager run is/is not in progress; None if unknown.
    The manager workflow was removed, so unless MANAGER_CHAIN=1 this makes no API call."""
    if os.environ.get("MANAGER_CHAIN", "0") != "1":
        return False
    ids = manager_runs_in_progress()
    return None if ids is None else bool(ids)


def wait_for_other_runs(max_wait=120, sleep=time.sleep):
    """Overlap guard on top of the workflow concurrency group: if another manager run
    is already in progress, wait for it; give up (exit) if it does not finish."""
    me = int(os.environ.get("GITHUB_RUN_ID", "0") or 0)
    waited = 0
    while True:
        ids = manager_runs_in_progress()
        others = [i for i in (ids or []) if i != me]
        if not others:
            return True
        if waited >= max_wait:
            log.error("another manager run %s is still in progress: exiting to avoid "
                      "two managers", others)
            return False
        log.warning("another manager run %s is in progress, waiting...", others)
        sleep(10)
        waited += 10


PASS_MIN_GAP = float(os.environ.get("STOP_PASS_MIN_GAP", "0") or 0)   # seconds; 0 = always run


def _pass_marker():
    d = os.environ.get("SPOT_CACHE_DIR", ".cache")
    return os.path.join(d, "stop_pass.json")


def _recent_pass():
    if PASS_MIN_GAP <= 0:
        return False
    try:
        with open(_pass_marker()) as f:
            return time.time() - json.load(f)["t"] < PASS_MIN_GAP
    except Exception:
        return False


def _mark_pass():
    if PASS_MIN_GAP <= 0:
        return
    try:
        os.makedirs(os.path.dirname(_pass_marker()) or ".", exist_ok=True)
        with open(_pass_marker(), "w") as f:
            json.dump({"t": time.time()}, f)
    except Exception:
        pass


def fallback_cycle():
    """Used by the scanners when no manager run is alive: one idempotent pass, so the
    ladder still advances at scanner cadence. If another scanner ran a pass within
    STOP_PASS_MIN_GAP seconds, this one is skipped and returns None (the caller then
    reads the state that pass saved). Returns the StopManager or None."""
    lock = acquire_lock(blocking=True)         # wait for a pass already in progress
    try:
        if _recent_pass():
            return None
        m = StopManager(meta_loader=lambda: load_scanner_meta(use_git=False))
        m._refresh_meta(max_age=0)
        m.cycle()
        _mark_pass()
        return m
    finally:
        lock.close()


# ===================================================================== entry point

def main(argv=None):
    botlog.setup()
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="run a single pass and exit")
    ap.add_argument("--max-seconds", type=float,
                    default=float(os.environ.get("MANAGER_RUN_SECONDS", "20400")))
    ap.add_argument("--poll", type=float, default=POLL)
    a = ap.parse_args(argv)

    if not fx.configured():
        log.error("BINANCE_API_KEY / BINANCE_API_SECRET are not set")
        return 2
    if fx.ENV == "live" and os.environ.get("CONFIRM_LIVE") != "YES":
        log.error("live mode needs CONFIRM_LIVE=YES")
        return 2
    lock = acquire_lock(blocking=False)
    if lock is None:
        log.error("another stop manager is already running on this machine: exiting")
        return 0
    if os.environ.get("GITHUB_RUN_ID") and not wait_for_other_runs():
        return 0

    pusher = gitsync.Pusher([STATE_FILE])
    m = StopManager(pusher=pusher)
    stopping = {"flag": False}

    def _sig(signum, _frm):
        log.warning("signal %s received, finishing the current cycle", signum)
        stopping["flag"] = True

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    if a.once:
        m._refresh_meta(max_age=0)
        m.cycle()
        if m.pusher:
            m.pusher.flush()
        return 0
    m.run(a.max_seconds, a.poll, stop_flag=lambda: stopping["flag"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
