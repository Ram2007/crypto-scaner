"""Recovery of positions the bot has no record of. Exchange calls are mocked.
Run: python3 test_recovery.py"""
import ast
import types

import futures_exec as fx

calls = {"closed": []}


def with_mocks(pos_rows, algo_rows):
    fx.positions = lambda sym=None: [p for p in pos_rows if sym is None or p["symbol"] == sym]
    fx.open_algo_orders = lambda sym=None: algo_rows
    fx.close_position = lambda sym, side: calls["closed"].append((sym, side))
    calls["closed"].clear()


def pos(sym, side, entry=1.0, qty=100.0, liq=0.5, lev=20):
    amt = qty if side == "long" else -qty
    return {"symbol": sym, "amt": amt, "qty": qty, "side": side, "entry": entry, "mark": entry,
            "liq": liq, "lev": lev}


def algo(sym, side, trigger, algo_id=1):
    return {"algo_id": algo_id, "client_id": "", "symbol": sym, "side": side, "type": "STOP_MARKET",
            "trigger": trigger, "qty": 0.0, "reduce_only": True, "close_position": True, "status": "NEW"}


# a) long with an exchange stop -> recovered, tracked with that stop
with_mocks([pos("AAAUSDT", "long", entry=2.0, qty=50.0)], [algo("AAAUSDT", "SELL", 1.8, 11)])
r = fx.recover_position("AAAUSDT", "long", tp_pct=0.05, loss_pct=0.02)
assert r and r["entry"] == 2.0 and r["stop"] == 1.8 and r["sl_id"] == 11 and r["recovered"]
assert abs(r["tp"] - 2.1) < 1e-9 and not calls["closed"]
print("ok  long with stop -> recovered at stop 1.8, tp 2.1")

# b) long with NO stop -> closed again, nothing tracked
with_mocks([pos("BBBUSDT", "long")], [])
assert fx.recover_position("BBBUSDT", "long", 0.05, 0.02) is None
assert calls["closed"] == [("BBBUSDT", "long")]
print("ok  long without stop -> closed, not tracked")

# c) no position on this side -> nothing to recover
with_mocks([pos("CCCUSDT", "short")], [algo("CCCUSDT", "BUY", 1.2)])
assert fx.recover_position("CCCUSDT", "long", 0.05, 0.02) is None and not calls["closed"]
print("ok  no long position -> None")

# d) short with stop above entry -> recovered; its stop is a BUY order
with_mocks([pos("DDDUSDT", "short", entry=3.0)], [algo("DDDUSDT", "BUY", 3.3, 22)])
r = fx.recover_position("DDDUSDT", "short", 0.05, 0.02)
assert r and r["stop"] == 3.3 and abs(r["tp"] - 2.85) < 1e-9
print("ok  short with stop -> recovered at stop 3.3, tp 2.85")

# e) untracked_positions: only this side, only symbols not already tracked
with_mocks([pos("EEEUSDT", "long"), pos("FFFUSDT", "long"), pos("GGGUSDT", "short")], [])
assert [p["symbol"] for p in fx.untracked_positions("long", {"EEEUSDT"})] == ["FFFUSDT"]
assert [p["symbol"] for p in fx.untracked_positions("short", set())] == ["GGGUSDT"]
print("ok  untracked_positions filters by side and tracked symbols")


# ---------- scanner adoption: extracted from the real files, run with stubs ----------
def adopt_fn(path, name):
    src = open(path).read()
    fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == name)
    return fn


def run_adopt(path, side, positions_list, recover_map):
    fn = adopt_fn(path, "adopt_untracked")
    saved = []
    msgs = []
    ns = {
        "LIVE": True, "TP_PCT": 0.05, "MAX_LOSS_PCT": 0.02, "time": __import__("time"),
        "p": lambda x: f"{x:g}", "telegram": msgs.append, "save": lambda: saved.append(1),
        "active": {},
    }
    ns["fx"] = types.SimpleNamespace(
        untracked_positions=lambda s, tracked: [q for q in positions_list if q["side"] == s and q["symbol"] not in tracked],
        recover_position=lambda sym, s, t, l: recover_map.get(sym),
    )
    exec(compile(ast.Module(body=[fn], type_ignores=[]), path, "exec"), ns)
    ns["adopt_untracked"]()
    return ns["active"], msgs, saved


# long scanner: a recovered long is adopted; a position that could not be protected is not
act, msgs, saved = run_adopt(
    "gainers_gh.py", "long",
    [pos("HHHUSDT", "long"), pos("IIIUSDT", "long")],
    {"HHHUSDT": {"entry": 2.0, "stop": 1.8, "tp": 2.1, "qty": 50.0, "lev": 20},
     "IIIUSDT": None})
assert set(act) == {"HHHUSDT"}
t = act["HHHUSDT"]
assert t["stop"] == 1.8 and t["level"] is None and abs(t["risk"] - 0.2) < 1e-9 and t["step"] == 0
# past candles must not be checked against the stop: "last" is set to now, not 0
assert t["last"] > 1_700_000_000_000, t["last"]
assert msgs and "ADOPTED" in msgs[0] and saved
print("ok  long scanner adopts the protected position, skips the unprotected one, alerts once")

# short scanner: risk is stop minus entry, side is recorded
act, msgs, saved = run_adopt(
    "gainers_short.py", "short",
    [pos("JJJUSDT", "short", entry=3.0)],
    {"JJJUSDT": {"entry": 3.0, "stop": 3.3, "tp": 2.85, "qty": 40.0, "lev": 20}})
t = act["JJJUSDT"]
assert t["side"] == "short" and abs(t["risk"] - 0.3) < 1e-9 and t["level"] is None
print("ok  short scanner adopts with risk = stop - entry")

# nothing untracked -> no state change, no save
act, msgs, saved = run_adopt("gainers_gh.py", "long", [], {})
assert act == {} and not saved
print("ok  nothing to adopt -> no change")

print("recovery checks passed")
