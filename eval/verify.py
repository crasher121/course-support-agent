"""Проверка комплекта сохраненных результатов без запуска модели."""

import argparse
import json
from itertools import product
from pathlib import Path

from support.agent import MAX_STEPS
from support.setup import ROOT

from .run import CASES, SEEDS, summarize


def verify(folder):
    cases = {case["id"]: case["turns"] for case in json.loads(CASES.read_text(encoding="utf-8"))}
    rows = [
        json.loads(line)
        for line in (folder / "traces.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"))
    expected = set(product(cases, ("single", "agent"), SEEDS))
    keys = {(r["case"], r["variant"], r["seed"]) for r in rows}
    if keys != expected or len(rows) != len(expected):
        raise ValueError("Неполный набор или дубликаты прогонов")
    for r in rows:
        errors = []
        steps = []
        for i, (t, spec) in enumerate(zip(r["turns"], cases[r["case"]], strict=True)):
            if (
                t["request"] != spec.get("ask", spec.get("decision"))
                or len(t["steps"]) > MAX_STEPS
                or "ticket" in t
            ):
                raise ValueError(f"{r['case']} / неверная трасса шага {i + 1}")
            errors.extend(f"{i + 1}: {p}" for p in t["errors"])
            steps.extend(t["steps"])
        if r["ok"] != (not errors) or r["errors"] != errors:
            raise ValueError(f"{r['case']} / неверный итог")
        for key in ("input", "output"):
            if r[key] != sum(s.get(key, 0) for s in steps):
                raise ValueError(f"{r['case']} / неверный счетчик токенов")
        if r["ms"] != round(sum(t["ms"] for t in r["turns"]), 2):
            raise ValueError(f"{r['case']} / неверное время")
    if summary["results"] != summarize(rows):
        raise ValueError("Сводка не совпадает с трассами")
    print(f"Проверено диалогов: {len(rows)}")
    for name, result in summary["results"].items():
        print(name, result["total"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", nargs="?", type=Path, default=ROOT / "artifacts")
    verify(parser.parse_args().folder)
