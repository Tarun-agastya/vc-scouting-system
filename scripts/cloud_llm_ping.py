"""
Is the company GPT reachable, and does it answer the way HubDrive needs?
One call with a MADE-UP sentence — no startup, no person, nothing from the
database. Plan C0, Dec 2026.

    python3 scripts/cloud_llm_ping.py --i-have-approval

Needs in .env (the key is never printed, and neither is the address):
    CLOUD_LLM_ENABLED=true
    CLOUD_LLM_BASE_URL=...        from IT (…/v1, or the Azure deployment URL)
    CLOUD_LLM_API_KEY=...
    CLOUD_LLM_AUTH=bearer         or api-key for Azure
    CLOUD_LLM_MODEL=gpt-6-luna    or the Azure deployment name
    CLOUD_LLM_TASKS=              leave EMPTY: then no HubDrive job uses it yet

With CLOUD_LLM_TASKS empty, switching CLOUD_LLM_ENABLED on sends nothing by
itself — only this test (and, later, the benchmarks) can call it.

It checks, in order: the switch and settings, the call, the JSON-schema
answer HubDrive relies on, that a person's name goes out as a placeholder
and comes back as the name, and the time per call. On an error it says what
the HTTP status usually means. The call is recorded in cloud_llm_calls like
any other (task "ping").
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SENTENCE = ("Betonwerk Nordlicht is a made-up company from Kiel that makes concrete with less CO2. "
            "Its founder Anna Beispiel started it in 2024.")
SCHEMA = {
    "type": "object",
    "properties": {
        "company": {"type": "string"},
        "city": {"type": "string"},
        "founder": {"type": "string"},
        "is_startup": {"type": "boolean"},
    },
    "required": ["company", "city", "founder", "is_startup"],
}
SYSTEM = "Read the text and answer in JSON. Copy names exactly as written."

HINTS = {
    400: "the service refused part of the request; param= above names the setting (e.g. temperature: "
         "set CLOUD_LLM_TEMPERATURE or leave it out; response_format: the model can't give JSON-schema "
         "answers; model: wrong model or deployment name).",
    401: "the key was not accepted. Check CLOUD_LLM_API_KEY, and CLOUD_LLM_AUTH "
         "(bearer for OpenAI-style, api-key for Azure).",
    403: "the key is valid but not allowed to use this model. Ask IT to grant it.",
    404: "the address or model was not found. Check CLOUD_LLM_BASE_URL (…/v1, or Azure's "
         "…/openai/deployments/<name>/… ending in ?api-version=…) and CLOUD_LLM_MODEL.",
    429: "too many requests or no quota left on this key. Ask IT about the limits.",
}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--i-have-approval", action="store_true",
                    help="confirms the owner OK'd this test call (made-up text only)")
    args = ap.parse_args()
    if not args.i_have_approval:
        sys.exit("Add --i-have-approval to send one made-up sentence to the company GPT. Nothing was sent.")

    from reasoning import cloud_llm

    setup = cloud_llm.setup_report()
    print("Company GPT connection test")
    print(f"  switch on:     {'yes' if setup['enabled'] else 'NO'}")
    print(f"  address set:   {'yes' if setup['address_set'] else 'NO'}")
    print(f"  key set:       {'yes' if setup['key_set'] else 'NO'}")
    print(f"  auth:          {setup['auth']}")
    print(f"  model:         {setup['model']}")
    listed = sorted(cloud_llm.listed_tasks())
    print(f"  jobs listed:   {', '.join(listed) if listed else 'none (good: nothing real goes out)'}")
    if not (setup["enabled"] and cloud_llm.configured()):
        sys.exit("\nNot ready: set CLOUD_LLM_ENABLED=true, CLOUD_LLM_BASE_URL and CLOUD_LLM_API_KEY in .env. "
                 "Nothing was sent.")

    # 1. Which models may this key use? (no text is sent)
    try:
        models = cloud_llm.list_models()
        gpt = [m for m in models if m.startswith(("gpt", "o"))]
        print(f"\n  key accepted:  yes ({len(models)} models available)")
        if setup["model"] not in models:
            print(f"  model:         {setup['model']!r} is NOT in this key's list")
            luna = [m for m in gpt if "luna" in m.lower()] or [m for m in gpt if m.startswith("gpt-6")]
            if luna:
                print(f"  try:           CLOUD_LLM_MODEL={luna[0]}")
            print("  GPT models:    " + ", ".join(gpt[:40]) + (" …" if len(gpt) > 40 else ""))
            sys.exit("\nSet CLOUD_LLM_MODEL in .env to one of these and run the test again. "
                     "Only the model list was asked for; no text was sent.")
        print(f"  model:         {setup['model']} is available")
    except cloud_llm.CloudUnavailable as exc:
        if exc.status in HINTS:
            sys.exit(f"\nFAILED asking for the model list: HTTP {exc.status}: {HINTS[exc.status]}")
        print(f"\n  model list:    not available ({exc}); trying the call anyway")

    # 2. One call with the made-up sentence.
    # a test should not leave the cloud resting or count against today's limit check
    cloud_llm._cooldown_until = 0.0
    started = time.monotonic()
    try:
        out = cloud_llm.chat_json("ping", SYSTEM, SENTENCE, SCHEMA, max_tokens=200, ref="ping", benchmark=True)
    except cloud_llm.CloudUnavailable as exc:
        secs = time.monotonic() - started
        print(f"\nFAILED after {secs:.1f}s: {exc}")
        if exc.status in HINTS:
            print(f"  HTTP {exc.status}: {HINTS[exc.status]}")
        elif exc.status:
            print(f"  HTTP {exc.status}: the service had a problem; try again later or ask IT.")
        elif "Timeout" in str(exc) or "Connect" in str(exc):
            print("  No answer: check the address, and whether this Mac may reach it (VPN, firewall).")
        elif "JSONDecodeError" in str(exc) or "KeyError" in str(exc):
            print("  It answered, but not in the JSON shape HubDrive needs. The model may not support "
                  "JSON-schema answers.")
        cloud_llm._cooldown_until = 0.0
        sys.exit(1)
    secs = time.monotonic() - started
    cloud_llm._cooldown_until = 0.0

    shape_ok = isinstance(out, dict) and all(k in out for k in SCHEMA["required"])
    print(f"\nOK in {secs:.1f}s")
    print(f"  answer:        {out}")
    print(f"  JSON shape:    {'as required' if shape_ok else 'NOT as required'}")
    print(f"  read right:    {'yes' if (out.get('company') or '').startswith('Betonwerk') and 'Kiel' in (out.get('city') or '') else 'check the answer'}")
    print(f"  name masking:  {'the founder went out as a placeholder and came back as the name' if out.get('founder') == 'Anna Beispiel' else 'founder came back as ' + repr(out.get('founder'))}")
    print("\nNext: with your data protection officer's sign-off, run the per-job benchmarks (plan C4) "
          "before listing any job in CLOUD_LLM_TASKS.")


if __name__ == "__main__":
    main()
