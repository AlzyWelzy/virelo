# SPDX-License-Identifier: AGPL-3.0-or-later
"""Side-by-side quality check for a chat model behind an OpenAI-compatible endpoint.

Usage (in the api container, which has httpx and reaches the model servers):
  docker exec -i -e BASE=http://llm:8000/v1 -e MODEL=virelo-chat virelo-api-1 python3 - < infrastructure/inference/qcheck.py
Prints one JSON line per check plus a summary. Each check passes or fails on a deterministic rule.
"""

import json
import os
import re
import time

import httpx

BASE, MODEL = os.environ["BASE"], os.environ["MODEL"]
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Current weather for a city.",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
            },
        },
    }
]


def chat(messages, **kw):
    t = time.perf_counter()
    r = httpx.post(
        f"{BASE}/chat/completions",
        json={"model": MODEL, "messages": messages, "max_tokens": kw.pop("max_tokens", 2048), **kw},
        timeout=600,
    )
    r.raise_for_status()
    return r.json()["choices"][0]["message"], time.perf_counter() - t


def text(m):
    return (m.get("content") or "").strip()


def check_tools():
    """Agent loop (max 4 turns): both cities must be looked up and the final answer must use both results."""
    msgs = [{"role": "user", "content": "What's the weather in Paris and in Tokyo right now?"}]
    cities, turns, total, final = [], 0, 0.0, ""
    while turns < 4:
        m, dt = chat(msgs, tools=TOOLS, tool_choice="auto")
        turns, total = turns + 1, total + dt
        calls = m.get("tool_calls") or []
        if not calls:
            final = text(m)
            break
        msgs.append({"role": "assistant", "content": m.get("content"), "tool_calls": calls})
        for c in calls:
            city = json.loads(c["function"]["arguments"]).get("city", "")
            cities.append(city.lower())
            temp = "14°C, light rain" if "par" in city.lower() else "22°C, sunny"
            msgs.append({"role": "tool", "tool_call_id": c["id"], "content": temp})
    looked_up = any("paris" in c for c in cities) and any("tokyo" in c for c in cities)
    yield "tool_calls", looked_up, total, {"cities": cities, "turns": turns}
    yield "tool_answer", looked_up and "14" in final and "22" in final, total, {"answer": final[:160]}


def is_python_json(t):
    o = json.loads(re.sub(r"^```(json)?|```$", "", t.strip()).strip())
    return o.get("name", "").lower() == "python" and o.get("year") == 1991


def is_three_short_bullets(t):
    lines = [line for line in t.splitlines() if line.strip()]
    return len(lines) == 3 and all(line.startswith("- ") and len(line[2:].split()) < 8 for line in lines)


def check_simple():
    cases = [
        (
            "json",
            (
                'Return only a JSON object, no prose, with keys "name" (string) and "year" (integer) for the '
                "programming language created by Guido van Rossum."
            ),
            is_python_json,
        ),
        ("arithmetic", "What is 17 * 23 + 144 / 12? Reply with the number only.", lambda t: "403" in t),
        (
            "logic",
            (
                "All bloops are razzies. Some razzies are lazzies. Are all bloops definitely lazzies? "
                "Answer yes or no, then one sentence why."
            ),
            lambda t: t.lower().lstrip("*").startswith("no"),
        ),
        (
            "format",
            (
                "Give exactly three bullet points about green tea. Each bullet must start with '- ' and have "
                "fewer than 8 words. Output nothing else."
            ),
            is_three_short_bullets,
        ),
        (
            "translate_de",
            "Translate into German, output only the translation: The library opens at nine o'clock tomorrow.",
            lambda t: "bibliothek" in t.lower() and "neun" in t.lower() and "morgen" in t.lower(),
        ),
    ]
    for name, prompt, rule in cases:
        m, dt = chat([{"role": "user", "content": prompt}])
        t = text(m)
        try:
            ok = bool(rule(t))
        except Exception:
            ok = False
        yield name, ok, dt, {"out": t[:160]}


def check_needle(words=9000):
    filler = (
        "The committee reviewed routine maintenance logs for the northern depot and found nothing unusual. "
    )
    parts = [filler] * (words // 14)
    parts.insert(
        len(parts) * 2 // 3, "Note for auditors: the spare key code for cabinet 7 is VERMILION-4182. "
    )
    doc = "".join(parts)
    m, dt = chat(
        [
            {
                "role": "user",
                "content": doc + "\n\nWhat is the spare key code for cabinet 7? Reply with the code only.",
            }
        ]
    )
    t = text(m)
    yield f"needle_{words}w", "VERMILION-4182" in t, dt, {"out": t[:80]}


results = []
for gen in (check_tools(), check_simple(), check_needle()):
    try:
        for name, ok, dt, detail in gen:
            results.append(ok)
            print(json.dumps({"check": name, "pass": ok, "s": round(dt, 2), **detail}, ensure_ascii=False))
    except Exception as e:  # a failing request counts as a failed check
        results.append(False)
        print(json.dumps({"check": getattr(gen, "__name__", "?"), "pass": False, "error": str(e)[:300]}))
print(json.dumps({"model": MODEL, "passed": sum(results), "total": len(results)}))
