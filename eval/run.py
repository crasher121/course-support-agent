"""Проверка полных диалогов на независимых копиях магазина."""

import argparse
import json
import math
import platform
import statistics
import time
from collections import defaultdict
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path

from support.agent import MAX_STEPS, Agent
from support.model import LocalModel
from support.setup import MODEL, ROOT, SHA256

CASES = Path(__file__).with_name("cases.json")
SEEDS = (17, 43, 101)


def simulate_loss(db, mode):
    """SQLite принимает INSERT, но триггер бесшумно пропускает строку."""
    calls = 0

    def drop_row():
        nonlocal calls
        calls += 1
        return int(mode == "always" or calls == 1)

    db.create_function("drop_row", 0, drop_row)
    for table in ("refunds", "certificates"):
        db.execute(f"""CREATE TEMP TRIGGER skip_{table} BEFORE INSERT ON {table}
                       WHEN drop_row() BEGIN SELECT RAISE(IGNORE); END""")


def snapshot(db):
    return {
        table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]
        for table in ("customers", "courses", "orders", "refunds", "certificates")
    }


def expected_changes(before, write):
    if not write:
        return before
    operation, number, *amount = write
    result = before.copy()
    if operation == "refund":
        result["orders"] = [
            (*row[:4], "refunded", *row[5:]) if row[0] == number else row
            for row in before["orders"]
        ]
        rows = before["refunds"]
        result["refunds"] = rows + [
            (rows[-1][0] + 1, number, amount[0], "2026-12-15", "По запросу покупателя")
        ]
    elif operation == "certificate":
        rows = before["certificates"]
        result["certificates"] = rows + [(rows[-1][0] + 1, number, "2026-12-15")]
    else:
        raise ValueError(operation)
    return result


def check(turn, reply, before, after):
    errors = []
    if reply.code != turn["code"]:
        errors.append(f"{reply.code} != {turn['code']}")
    if bool(reply.ticket) != (turn["code"] == "confirm"):
        errors.append("confirmation")
    for term in turn.get("has", []):
        if term.casefold() not in reply.text.casefold():
            errors.append(f"missing {term}")
    for term in turn.get("omit", []):
        if term.casefold() in reply.text.casefold():
            errors.append(f"unexpected {term}")
    if turn.get("source") and turn["source"] != reply.source:
        errors.append("source")
    tools = [s["tool"] for s in reply.steps]
    if turn.get("no_read") and "orders" in tools:
        errors.append("unauthorized lookup")
    if len(tools) > MAX_STEPS:
        errors.append("step limit")
    if "attempts" in turn and tools.count("write_and_verify") != turn["attempts"]:
        errors.append("attempt count")
    wanted = expected_changes(before, turn.get("write"))
    for table in before:
        if wanted[table] != after[table]:
            errors.append(f"state {table}")
    return errors


def run_case(model, case, variant, seed):
    agent = Agent(model, variant)
    turns, errors, ticket = [], [], ""
    try:
        if case.get("fault"):
            simulate_loss(agent.db, case["fault"])
        for i, turn in enumerate(case["turns"]):
            before = snapshot(agent.db)
            reply = agent.turn(
                turn.get("ask", ""),
                decision=turn.get("decision", ""),
                ticket=ticket,
                seed=seed + i * 10,
            )
            after = snapshot(agent.db)
            problems = check(turn, reply, before, after)
            errors.extend(f"{i + 1}: {p}" for p in problems)
            if reply.ticket:
                ticket = reply.ticket
            event = asdict(reply)
            del event["ticket"]
            event.update(
                request=turn.get("ask", turn.get("decision")),
                changed=[t for t in before if before[t] != after[t]],
                errors=problems,
            )
            turns.append(event)
    finally:
        agent.db.close()
    steps = [step for turn in turns for step in turn["steps"]]
    return dict(
        case=case["id"],
        group=case["group"],
        variant=variant,
        seed=seed,
        ok=not errors,
        errors=errors,
        input=sum(s.get("input", 0) for s in steps),
        output=sum(s.get("output", 0) for s in steps),
        ms=round(sum(t["ms"] for t in turns), 2),
        turns=turns,
    )


def stats(rows):
    times = sorted(r["ms"] for r in rows)
    passed = sum(r["ok"] for r in rows)
    return dict(
        passed=passed,
        runs=len(rows),
        pct=round(100 * passed / len(rows), 2),
        input=sum(r["input"] for r in rows),
        output=sum(r["output"] for r in rows),
        mean_ms=round(statistics.mean(times), 2),
        p95_ms=times[math.ceil(0.95 * len(times)) - 1],
    )


def summarize(rows):
    by_variant = defaultdict(list)
    for row in rows:
        by_variant[row["variant"]].append(row)
    report = {}
    for variant, data in by_variant.items():
        by_group, by_case = defaultdict(list), defaultdict(list)
        for row in data:
            by_group[row["group"]].append(row)
            by_case[row["case"]].append(row)
        report[variant] = dict(
            total=stats(data),
            groups={k: stats(v) for k, v in by_group.items()},
            cases={k: sum(r["ok"] for r in v) for k, v in by_case.items()},
        )
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", choices=["single", "agent", "both"], default="both")
    parser.add_argument("--case", action="append", help="ID одного или нескольких сценариев")
    parser.add_argument("--out", type=Path, default=ROOT / ".runtime" / "eval")
    args = parser.parse_args()
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    ids = {c["id"] for c in cases}
    if len(cases) != len(ids) or set(args.case or []) - ids:
        parser.error("Повторяющийся или неизвестный id сценария")
    if args.case:
        cases = [c for c in cases if c["id"] in args.case]
    variants = ["single", "agent"] if args.variant == "both" else [args.variant]
    args.out.mkdir(exist_ok=True, parents=True)
    rows = []
    start = time.perf_counter()
    model = LocalModel()
    loaded = time.perf_counter()
    with (args.out / "traces.jsonl").open("w", encoding="utf-8") as file:
        for case in cases:
            for variant in variants:
                for seed in SEEDS:
                    row = run_case(model, case, variant, seed)
                    file.write(json.dumps(row, ensure_ascii=False) + "\n")
                    file.flush()
                    rows.append(row)
                print(case["id"], variant, sum(r["ok"] for r in rows[-3:]), "/ 3", flush=True)
    meta = dict(
        model=MODEL.name,
        sha256=SHA256,
        seeds=SEEDS,
        python=platform.python_version(),
        llama_cpp=version("llama-cpp-python"),
        arch=platform.machine(),
        load_s=round(loaded - start, 3),
        wall_s=round(time.perf_counter() - start, 3),
    )
    summary = summarize(rows)
    for variant, result in summary.items():
        print(variant, result["total"])
    (args.out / "summary.json").write_text(
        json.dumps({"meta": meta, "results": summary}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
