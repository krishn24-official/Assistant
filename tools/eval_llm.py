"""
Score language-model providers on the assistant's real commands: does it pick
the right action with the right details, and how fast?

    python tools/eval_llm.py --providers local          # the offline model (start tools/local_llm.py first)
    python tools/eval_llm.py --providers groq,local     # compare with the cloud
    python tools/eval_llm.py --providers local --runs 3 # repeat for steadier timings

Each case calls the provider directly (no fallback), with exactly the system
prompt and context text the assistant uses.
"""
import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "brain"))
sys.path.insert(0, os.path.join(ROOT, "windows_client"))

import llm_providers as lp          # noqa: E402
from dialog_context import clarification_context, draft_context, mail_context   # noqa: E402

DRAFT = draft_context({"to": "krishna@example.com", "subject": "Hello", "body": "Hello"})
QUESTION = clarification_context({"question": "What would you like to say to Rahul?",
                                  "action": "draft_message", "contact": "Rahul"})
MAIL = mail_context({"from": "Priya Sharma <priya@example.com>", "subject": "Lunch tomorrow?"})


def has(field, *words):
    """Check: params[field] mentions all words (case-insensitive)."""
    def check(p):
        v = str(p.get(field, "")).lower()
        return all(w in v for w in words)
    check.__doc__ = f"{field} contains {words}"
    return check


def anything(p):
    return True


# (spoken text, context, accepted actions, detail check)
CASES = [
    ("Open Chrome.", None, {"open_app"}, has("app_name", "chrome")),
    ("Play relaxing music on YouTube.", None, {"play_video"}, has("query", "relaxing")),
    ("Search for the latest AI news.", None, {"web_search"}, has("query", "ai")),
    ("What is the capital of France?", None, {"answer_question"}, has("question", "france")),
    ("Open my downloads folder.", None, {"open_folder"}, has("name", "download")),
    ("Check my email.", None, {"check_mail"}, anything),
    ("Email myself saying buy milk.", None, {"send_email"}, lambda p: "my" in str(p.get("to", "")).lower()
     or str(p.get("to", "")).lower() == "me"),
    ("Send an email to Priya saying the report is ready.", None, {"send_email"}, has("to", "priya")),
    ("Call Rahul.", None, {"cannot_do"}, anything),
    ("Stop the music.", None, {"cannot_do"}, anything),
    ("asdf qwerty blah", None, {"no_action"}, anything),
    ("Open YouTube.", None, {"open_website", "open_app"},
     lambda p: "youtube" in str(p.get("site", p.get("app_name", ""))).lower()),
    ("Create a folder called projects on the desktop.", None, {"create_folder"}, has("name", "project")),
    ("Find my resume file.", None, {"search_files"}, has("query", "resume")),
    ("Play the new Avengers trailer.", None, {"play_video"}, has("query", "avengers")),
    ("Send a WhatsApp message to Rahul saying I'm running late.", None, {"draft_message"}, has("contact", "rahul")),
    ("Remind me in 20 minutes to drink water.", None, {"set_reminder"}, has("label", "water")),
    ("Change the subject to Monday meeting.", DRAFT, {"edit_draft"}, has("subject", "monday")),
    ("Right from Naruto.", DRAFT, {"edit_draft"}, has("body", "naruto")),
    ("Open Chrome.", DRAFT, {"open_app"}, has("app_name", "chrome")),
    ("Tell him I'm running late.", QUESTION, {"draft_message"}, has("intent", "late")),
    ("Close Chrome.", QUESTION, {"cannot_do"}, anything),
    ("Tell her one pm works for me.", MAIL, {"reply_email"},
     lambda p: any(w in str(p.get("instruction", "")).lower() for w in ("1", "one"))),
    ("Say I'm busy this week.", MAIL, {"reply_email"}, has("instruction", "busy")),
    ("Open Chrome.", MAIL, {"open_app"}, has("app_name", "chrome")),
    ("Play Arijit Singh songs on YouTube.", MAIL, {"play_video"}, has("query", "arijit")),
]


def run_case(fn, text, context):
    prompt = lp.SYSTEM_PROMPT + (f"\n\nAdditional context:\n{context}" if context else "")
    t0 = time.perf_counter()
    try:
        out = fn(prompt, text)
        err = None
    except lp.ProviderError as e:
        out, err = None, str(e)
    return out, err, time.perf_counter() - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--providers", default="local")
    ap.add_argument("--runs", type=int, default=1)
    args = ap.parse_args()

    summary = []
    for name in [p.strip() for p in args.providers.split(",")]:
        fn = lp._PROVIDER_FUNCS.get(name)
        if not fn:
            print(f"unknown provider {name}")
            continue
        print(f"\n== {name}")
        ok = total = 0
        times, misses = [], []
        for text, ctx, actions, check in CASES:
            for _ in range(args.runs):
                out, err, secs = run_case(fn, text, ctx)
                times.append(secs)
                total += 1
                good = out is not None and out["action"] in actions and check(out["params"])
                ok += good
                if not good:
                    got = err or f"{out['action']} {out['params']}"
                    misses.append((text, {DRAFT: "draft open", QUESTION: "after question", MAIL: "reading mail"}.get(ctx, ""), got))
                if name != "local":
                    time.sleep(4)             # stay under free-tier rate limits
        times.sort()
        summary.append((name, ok, total, sum(times) / len(times), times[int(0.9 * (len(times) - 1))]))
        for text, where, got in misses:
            print(f"  MISS {text!r} {f'({where})' if where else ''} -> {str(got)[:150]}")

    print(f"\n{'provider':10} {'correct':>10} {'avg sec':>8} {'p90 sec':>8}")
    for name, ok, total, avg, p90 in summary:
        print(f"{name:10} {ok:4}/{total:<4} {avg:8.2f} {p90:8.2f}")


if __name__ == "__main__":
    main()
