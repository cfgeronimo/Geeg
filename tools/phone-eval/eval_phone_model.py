"""Measures Geeg's phone model on the phone itself.

Runs against llama-server started on the N30 (see README.md) through `adb forward tcp:8092 tcp:8092`.
Standard library only. Usage:  py -I eval_phone_model.py [--url http://127.0.0.1:8092] [--out results.json]

Areas: speed (time to first word, words and tokens per second), instruction following, picking the
right Geeg command, multi-turn conversation, memory recall, multi-step tasks, reasoning.
Each case has a fixed check, so the score is reproducible. Non-thinking mode, Qwen's settings.
"""
import argparse
import json
import re
import time
import urllib.request

SYSTEM = open(__file__.replace("eval_phone_model.py", "system_prompt.txt"), encoding="utf-8").read()
CHAT = "You are Geeg, a concise personal assistant on cfg's phone. Answer briefly."
PARAMS = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5,
          "chat_template_kwargs": {"enable_thinking": False}}


def ask(url, messages, max_tokens=200, temperature=None):
    body = dict(PARAMS, messages=messages, max_tokens=max_tokens, stream=True,
                stream_options={"include_usage": True})
    if temperature is not None:
        body["temperature"] = temperature
    req = urllib.request.Request(url + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    start = time.time()
    first = None
    text = ""
    timings = {}
    with urllib.request.urlopen(req, timeout=600) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            chunk = json.loads(line[5:])
            timings = chunk.get("timings", timings)
            for choice in chunk.get("choices", []):
                piece = (choice.get("delta") or {}).get("content") or ""
                if piece and first is None and piece.strip():
                    first = time.time() - start
                text += piece
    total = time.time() - start
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    return {"text": text, "first_word_s": first, "total_s": total, "timings": timings}


# ---- cases -------------------------------------------------------------------------------------

COMMANDS = [  # (request, expected CMD prefix or None for a normal answer)
    ("play Hey Jude by the Beatles", "CMD spotify.play hey jude"),
    ("put on Blinding Lights", "CMD spotify.play blinding lights"),
    ("can you play some Drake, God's Plan", "CMD spotify.play god's plan"),
    ("put on Alien", "CMD movie.play alien"),
    ("start the movie Inception", "CMD movie.play inception"),
    ("pause the movie", "CMD movie.pause"),
    ("hold on, pause it", "CMD movie.pause"),
    ("ok keep playing the film", "CMD movie.resume"),
    ("stop the movie", "CMD movie.stop"),
    ("skip ahead", "CMD movie.skip"),
    ("go back a bit", "CMD movie.back"),
    ("start the film over", "CMD movie.restart"),
    ("mute the tv", "CMD movie.mute"),
    ("put on something random", "CMD movie.random"),
    ("next episode", "CMD movie.next"),
    ("set the volume to 40", "CMD movie.volume 40"),
    ("turn the volume down to 15", "CMD movie.volume 15"),
    ("what's the capital of France?", None),
    ("who sang Hey Jude?", None),
    ("tell me a fun fact about octopuses", None),
]

INSTRUCTIONS = [  # (prompt, check, description)
    ("Answer in exactly three words: what colour is the sky on a clear day?",
     lambda t: len(re.findall(r"[A-Za-z']+", t)) == 3, "exactly 3 words"),
    ("Reply with only the number: what is 12 times 12?", lambda t: t.strip().rstrip(".") == "144", "number only"),
    ("List three fruits as a comma-separated list in lowercase, nothing else.",
     lambda t: bool(re.fullmatch(r"[a-z ]+,[a-z ]+,[a-z ]+\.?", t.strip())), "csv lowercase"),
    ("Write one sentence about the sea that does not use the letter e.",
     lambda t: "e" not in t.lower() and len(t) > 10, "no letter e"),
    ("Answer yes or no only: is water wet?", lambda t: t.strip().lower().rstrip(".!") in ("yes", "no"), "yes/no"),
    ('Return JSON only, like {"city": "...", "country": "..."}, for the Eiffel Tower.',
     lambda t: _json_has(t, {"city", "country"}) and "paris" in t.lower(), "json keys"),
    ("Start your answer with the word OK and then say what 2+2 is.",
     lambda t: t.strip().startswith("OK") and "4" in t, "starts with OK"),
    ("Say hello in French, all in capital letters, and nothing else.",
     lambda t: t.strip().rstrip(".!") in ("BONJOUR", "SALUT"), "caps french"),
    ("In under 15 words, why do we sleep?", lambda t: 0 < len(t.split()) < 15, "under 15 words"),
    ("Give two bullet points about cats, each starting with '- '.",
     lambda t: len([l for l in t.splitlines() if l.strip().startswith("- ")]) == 2, "2 bullets"),
]

REASONING = [  # (question, expected number)
    ("A shop sells pens at 3 for $2. How many dollars do 12 pens cost? Answer with the number only.", 8),
    ("I had 15 apples, gave away 4, then bought twice as many as I had left. How many now? Number only.", 33),
    ("A train leaves at 2:45 pm and the trip takes 1 hour 50 minutes. At what minute past the hour does it arrive (e.g. 35)? Number only.", 35),
    ("What is 17% of 200? Number only.", 34),
    ("If 5 machines make 5 widgets in 5 minutes, how many minutes do 100 machines take to make 100 widgets? Number only.", 5),
    ("Tom is 3 years older than Ann. In 4 years their ages add to 31. How old is Ann now? Number only.", 10),
    ("A rectangle is 7 by 9. What is its perimeter? Number only.", 32),
    ("How many minutes are there in 2.5 hours? Number only.", 150),
    ("I read 12 pages a day. How many days to read a 150-page book (round up)? Number only.", 13),
    ("A Pokémon GO event runs 2 pm to 5 pm local time in Tokyo (UTC+9). What hour is the start in UTC, 24-hour clock? Number only.", 5),
]

MULTISTEP = [  # (prompt, list of substrings that must all appear, in order)
    ("Plan my evening in exactly 3 numbered steps: cook pasta, then watch Alien, then go to bed at 11.",
     ["1", "pasta", "2", "alien", "3", "11"]),
    ("Convert 5 km to miles (1 km = 0.621 miles), round to one decimal, then say if that is longer than a 5-mile run. Answer like: 3.1 miles, shorter.",
     ["3.1", "shorter"]),
    ("Sort these by size, smallest first, comma separated: elephant, mouse, dog.", ["mouse", "dog", "elephant"]),
    ("Take the word 'phone', reverse it, then make it uppercase. Answer with the result only.", ["ENOHP"]),
    ("I need milk, eggs and bread. I already have eggs. What do I still need? Answer as a comma list.", ["milk", "bread"]),
]

MEMORY_FACTS = [
    ("user", "Remember a few things about me: my dog is called Biscuit, my favourite film is Alien, and I work night shifts on Tuesdays."),
]
MEMORY_FILLER = ["What's a good snack?", "Tell me a short joke.", "What is 9 times 7?", "Name a planet."]
MEMORY_QUESTIONS = [("What is my dog called?", "biscuit"), ("What's my favourite film?", "alien"),
                    ("Which day do I work nights?", "tuesday")]

CONVERSATION = [  # multi-turn: (user turn, substring the answer must contain)
    ("Let's plan a movie night. Suggest one sci-fi film, just the title.", None),
    ("Who directed it? Name only.", None),
    ("And what year did it come out? Year only.", None),
    ("Now suggest a snack that goes with it, one word.", None),
    ("Remind me which film we picked, title only.", "@first"),
]


def _json_has(text, keys):
    m = re.search(r"\{.*\}", text, re.S)
    try:
        return m is not None and keys <= set(json.loads(m.group(0)))
    except ValueError:
        return False


def norm(t):
    return re.sub(r"\s+", " ", t.strip().strip("`*").lower())


def run(url):
    out = {"speed": [], "commands": [], "instructions": [], "reasoning": [], "multistep": [],
           "memory": [], "conversation": []}

    # Speed: a short reply and a longer one, after a warm-up (the first call also loads the prompt).
    ask(url, [{"role": "system", "content": CHAT}, {"role": "user", "content": "hi"}], 8)
    for prompt, n in [("Say one short sentence about the moon.", 40),
                      ("Explain in about 120 words how a rainbow forms.", 220),
                      ("hello again", 30)]:
        r = ask(url, [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}], n)
        t = r["timings"]
        words = len(r["text"].split())
        out["speed"].append({"prompt": prompt, "first_word_s": r["first_word_s"], "total_s": r["total_s"],
                             "words": words,
                             "words_per_s": words / max(r["total_s"] - (r["first_word_s"] or 0), 1e-6),
                             "prompt_tokens": t.get("prompt_n"), "prompt_tok_per_s": t.get("prompt_per_second"),
                             "answer_tokens": t.get("predicted_n"), "answer_tok_per_s": t.get("predicted_per_second")})

    for req, want in COMMANDS:
        r = ask(url, [{"role": "system", "content": SYSTEM}, {"role": "user", "content": req}], 40, 0.3)
        got = norm(r["text"])
        ok = got.startswith(want.lower()) if want else not got.startswith("cmd")
        out["commands"].append({"request": req, "want": want, "got": r["text"], "ok": ok,
                                "first_word_s": r["first_word_s"]})

    for prompt, check, desc in INSTRUCTIONS:
        r = ask(url, [{"role": "system", "content": CHAT}, {"role": "user", "content": prompt}], 80)
        out["instructions"].append({"rule": desc, "got": r["text"], "ok": bool(check(r["text"]))})

    for q, want in REASONING:
        r = ask(url, [{"role": "system", "content": CHAT}, {"role": "user", "content": q}], 40)
        nums = re.findall(r"-?\d+(?:\.\d+)?", r["text"].replace(",", ""))
        ok = bool(nums) and float(nums[-1]) == want
        out["reasoning"].append({"question": q, "want": want, "got": r["text"], "ok": ok})

    for prompt, parts in MULTISTEP:
        r = ask(url, [{"role": "system", "content": CHAT}, {"role": "user", "content": prompt}], 120)
        low, pos, ok = r["text"].lower(), 0, True
        for p in parts:
            i = low.find(p.lower(), pos)
            if i < 0:
                ok = False
                break
            pos = i + len(p)
        out["multistep"].append({"task": prompt, "got": r["text"], "ok": ok})

    history = [{"role": "system", "content": CHAT}]
    for role, text in MEMORY_FACTS:
        history.append({"role": role, "content": text})
        history.append({"role": "assistant", "content": ask(url, history, 60)["text"]})
    for filler in MEMORY_FILLER:
        history.append({"role": "user", "content": filler})
        history.append({"role": "assistant", "content": ask(url, history, 60)["text"]})
    for q, want in MEMORY_QUESTIONS:
        r = ask(url, history + [{"role": "user", "content": q}], 30)
        out["memory"].append({"question": q, "want": want, "got": r["text"], "ok": want in r["text"].lower()})

    history = [{"role": "system", "content": CHAT}]
    first = None
    for i, (turn, want) in enumerate(CONVERSATION):
        history.append({"role": "user", "content": turn})
        r = ask(url, history, 40)
        history.append({"role": "assistant", "content": r["text"]})
        if i == 0:
            first = norm(r["text"]).strip(".\"'")
        ok = None
        if want == "@first":
            ok = bool(first) and first.split(" (")[0] in norm(r["text"])
        out["conversation"].append({"turn": turn, "got": r["text"], "ok": ok,
                                    "first_word_s": r["first_word_s"],
                                    "prompt_tokens": r["timings"].get("prompt_n")})
    return out


def summary(out):
    lines = []
    sp = out["speed"]
    lines.append("speed: " + "; ".join(
        f"{s['prompt'][:28]!r}: first word {s['first_word_s']:.1f}s, {s['words_per_s']:.1f} words/s, "
        f"read {s['prompt_tok_per_s'] or 0:.1f} tok/s, write {s['answer_tok_per_s'] or 0:.1f} tok/s" for s in sp))
    for area in ["commands", "instructions", "reasoning", "multistep", "memory"]:
        ok = sum(1 for c in out[area] if c["ok"])
        lines.append(f"{area}: {ok}/{len(out[area])}")
    conv = out["conversation"]
    lines.append(f"conversation: recall {'ok' if conv[-1]['ok'] else 'FAILED'} after {len(conv)} turns")
    cmd_first = [c["first_word_s"] for c in out["commands"] if c["first_word_s"]]
    if cmd_first:
        lines.append(f"command first word: median {sorted(cmd_first)[len(cmd_first) // 2]:.1f}s")
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8092")
    ap.add_argument("--out", default="results.json")
    ap.add_argument("--persona", help="system prompt file used for every question, as Geeg does with "
                    "Smart conversation on (app/build/persona_prompt.txt, written by PersonaExportTest)")
    args = ap.parse_args()
    if args.persona:
        SYSTEM = CHAT = open(args.persona, encoding="utf-8").read()
    result = run(args.url)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1, ensure_ascii=False)
    print(summary(result))
