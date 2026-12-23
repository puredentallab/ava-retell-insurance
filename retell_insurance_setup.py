#!/usr/bin/env python3
"""Pure Dental insurance voice agent on Retell - v1 setup (general Q&A + message-taking).

Stdlib only. Reads the agent prompt from insurance_agent_prompt.md next to this file.
Writes created IDs to retell_insurance_state.json next to this file.

Environment:
  RETELL_API_KEY        required
  RETELL_KB_ID          required for create  (the id printed by create-kb, after the insurance
                                              Google Doc has been added to it in the dashboard)
  RETELL_VOICE_ID       optional for create (default CURRENT_VOICE, retell-Kate; never sent by update-agent)
  RETELL_WEBHOOK_URL    optional  (public voice-hooks URL; if unset the account-level webhook applies)
  RETELL_MODEL          optional  (default gpt-4.1; Claude models are refused by design)

Profiles (--profile, default prod):
  prod   the insurance agent: retell_insurance_state.json + insurance_agent_prompt.md,
         named AGENT_NAME. Unchanged from before --profile existed.
  dev    the front-desk dev agent: retell_dev_state.json + front_desk_prompt.md, named
         "PD Front Desk v2 (dev)", voice retell-Kate, same KB and settings as prod.
         It never sends webhooks anywhere real: its agent-level webhook_url is
         DEV_WEBHOOK_SINK (an RFC 2606 .invalid host that cannot resolve). Retell
         ignores the account-level webhook for an agent that has its own webhook_url,
         so dev calls reach neither voice-hooks nor any account-level webhook.
         RETELL_WEBHOOK_URL is ignored for dev. RETELL_KB_ID defaults to prod's kb_id.

Usage: retell_insurance_setup.py [--profile prod|dev] <command>

Commands:
  preflight       check the key, list existing agents and their voices, check the KB status
  create-kb       create the knowledge base with single-chunk settings and one seed text source
                  (Retell refuses a KB with no source; run once, first)
  delete-seed     delete the seed source from RETELL_KB_ID and print the remaining sources
  create         create the Retell LLM and the agent (refuses if a state file already exists,
                  or if the KB still holds the seed source or has no other source)
  update-prompt   push the current insurance_agent_prompt.md to the existing LLM
  update-agent    push post-call fields, pronunciation dictionary and boosted keywords
                  to the existing agent (never creates one)
  show            read the LLM and agent back from Retell and print what is actually there
"""
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.retellai.com"
HERE = pathlib.Path(__file__).resolve().parent
STATE = HERE / "retell_insurance_state.json"
PROMPT = HERE / "insurance_agent_prompt.md"
PROD_STATE = STATE

# Agent-level webhook for the dev profile. .invalid never resolves (RFC 2606), so
# Retell cannot deliver anything; having it set at all is what stops the
# account-level webhook for this agent.
DEV_WEBHOOK_SINK = "https://dev-no-webhook.invalid/retell"
PROFILES = {
    "prod": {"state": "retell_insurance_state.json", "prompt": "insurance_agent_prompt.md",
             "agent_name": "PD Insurance QA v1 (test)", "voice": "retell-Kate",
             "webhook_sink": None,
             # Retell deletes ITS stored recordings/transcripts/logs about this many days
             # after the call starts (daily job). The receiver downloads the recording and
             # archives it to Drive within minutes of call_analyzed, so this does not
             # touch our copy. None = leave the agent's setting alone.
             "retention_days": 30,
             # Retell reminder after caller silence (default 10000 ms when unset).
             # 30 s from 2026-12-10: at 10 s Ava said "Still there?" while a caller
             # was finding his card. reminder_max_count is left unset (Retell's
             # default). None = leave the agent's setting alone.
             "reminder_trigger_ms": 30000,
             # Retell interruption_sensitivity, 0-1; unset = API default 1 (easiest
             # to interrupt). 0.8 from 2026-12-10: at 1, callers' "K."/"okay" cut Ava
             # off mid read-back (call_...465041a0). Retell's background-noise guide
             # steps it down by 0.1 at a time (its example: 0.9 -> 0.8) and warns that
             # lower values make real interruptions harder. None = leave it alone.
             "interruption_sensitivity": 0.8,
             # Agent timezone (IANA). Unset = America/Los_Angeles, which made 9:56 AM ET
             # read as before opening on 2026-12-17 (v11 said "out of the office").
             # The prompt also names {{current_time_America/New_York}} explicitly.
             # None = leave the agent's setting alone.
             "timezone": "America/New_York",
             # Prod-only pronunciation dictionary; None = PRONUNCIATION_DICTIONARY (dev).
             # Hauppauge /ˈhɔpɔɡ/ (HAW-pawg) from 2026-12-10: with /ˈhɔːpɒɡ/ the
             # 12:58 call recording had both vowels as a flat "ah" (HAH-pahg).
             "pronunciation_dictionary": [
                 {"word": "Hauppauge", "alphabet": "ipa", "phoneme": "ˈhɔpɔɡ"},
                 {"word": "Manorville", "alphabet": "ipa", "phoneme": "ˈmænərvɪl"},
                 {"word": "Totowa", "alphabet": "ipa", "phoneme": "ˈtoʊtəwə"}],
             # LLM model, as live since 2026-12-09 13:33 ET (set in the dashboard).
             # model_config.primary per Retell's 01/31/2027 notice that retires the
             # top-level "model". Used by create only; update-prompt never sends it,
             # and show compares it. None = the legacy RETELL_MODEL path (dev).
             "model_config": {"type": "cascading",
                              "primary": {"model": "tell-1", "tier": "standard"},
                              "temperature": 0},
             # Retell LLM default_dynamic_variables. {} = no defaults. The user_number
             # default ("unavailable", 2026-12-09) was removed the same day: on the first
             # real phone call (call_ee4bbf09...) Ava did not offer caller ID although
             # from_number was +1 and 10 digits, most likely because the default won
             # over the real number. The prompt alone now guards web calls: the caller-ID
             # line only for +1 and exactly 10 digits; raw {{...}} text means none.
             # None = leave the LLM's setting alone.
             "default_dynamic_variables": {},
             # Prod-only post-call field descriptions (dev keeps POST_CALL_FIELDS as is).
             "post_call_descriptions": {
                 # 2026-12-22: of 248 stored calls, 9 had an empty name although the
                 # caller answered the name question, 1 held an office/company word and
                 # up to 4 a staff member's name the caller did not give as their own.
                 "caller_name":
                     "The caller's OWN first and last name, as the caller said it about "
                     "themselves (for example in answer to \"Can I get your name?\"). If they "
                     "gave only a first name, just that. Never the name of the person they "
                     "asked for or asked to speak with (a staff member, a doctor or a "
                     "coordinator); never an office or location, an insurance carrier, a "
                     "company, a lab or a department. Empty if the caller did not give "
                     "their own name.",
                 "answered_from_knowledge_base":
                     "True if the agent gave the caller a substantive answer to their question, "
                     "whether from the plan list or from its approved wording (for example the "
                     "out-of-network wording or the Hauppauge and Garden City wording), or gave "
                     "an office's hours; false if it said it did not have the information (for "
                     "example holiday hours or an address) or the "
                     "caller left before getting an answer.",
                 "message_taken":
                     "False for an automated call (automated_call is true). True when the agent "
                     "could not hear the caller and said \"Our team will call you back at this "
                     "number\" (the caller ID): that is a callback for the insurance team. "
                     "True when a caller who would not give a name agreed to be called back "
                     "(yes to \"Can our team call you back at this number?\", or gave a "
                     "number): that is a callback for the insurance team without a name. "
                     "True whenever the agent collected the caller's details for a follow-up "
                     "(at least a name or a callback number), for anyone: the insurance team, "
                     "the treatment coordinator, the surgical coordinator or the front desk. "
                     "Also true for an information-only message (a caller who only passed on "
                     "information, such as an insurance company representative, another "
                     "office, a lab or a vendor, or who said they cannot be called back); "
                     "for those, callback_requested is false. "
                     "False if no details were collected.",
                 "callback_number":
                     "Callback phone number confirmed on the call, digits only. Empty if not "
                     "given, including when the agent could not hear the caller and said the "
                     "team will call back at this number, or the caller said yes to \"Can our team "
                     "call you back at this number?\" (the caller ID is used then).",
                 "callback_preference":
                     "text or call only if the caller volunteered a preference on their "
                     "own; otherwise not_asked. The agent never asks how the caller wants "
                     "to be contacted.",
                 "message_for":
                     "Who the message is for. insurance_team: any question about insurance, "
                     "including what insurance will cover for any treatment, implants included, "
                     "except from callers at the Hauppauge or Garden City office. "
                     "surgical_coordinator: any insurance question from a caller at the "
                     "Hauppauge or Garden City office, and cost or treatment plan questions about "
                     "a Four Ever Smile or full-arch treatment the caller confirmed. "
                     "treatment_coordinator: cost or treatment plan questions about any other "
                     "treatment, including a single implant, crown or veneer. front_desk: any "
                     "message for a person the caller asked to speak with by name, whatever the "
                     "topic, insurance included; and any other request that is neither an "
                     "insurance question nor a treatment cost or treatment plan question, such as "
                     "holiday hours, an address, appointments or scheduling changes, billing, a "
                     "question for the doctor, or a general request. An information-only message "
                     "follows the same rules: a person named -> front_desk; an insurance or claim "
                     "matter -> insurance_team; otherwise front_desk. If one message holds both "
                     "an insurance or cost question and another request, and the caller did not "
                     "ask for a person by name, choose the team for the insurance or cost "
                     "question. A caller returning a call from the office (a returned or "
                     "missed call, 'you called me') -> insurance_team. A caller the agent could "
                     "not hear, when it said \"Our team will call you back at this number\" -> "
                     "insurance_team. A caller who asked for a live person, would not give a "
                     "name and agreed to a callback -> insurance_team. none: no message was taken, including every automated "
                     "call.",
                 "insurance_question":
                     "The caller's question in one or two sentences; for a front desk message, "
                     "the caller's request. If the caller asked for a person by name, start with "
                     "that name, for example 'Asked for Laurie regarding his MetLife insurance.' "
                     "If the caller asked for a live person (an operator, someone live, a real "
                     "person), start with that, for example 'Asked for a live person; wants to "
                     "know if his Aetna card was received.' "
                     "If that caller would not give a name but agreed to a callback: 'Asked for "
                     "a live person; gave no name, agreed to a callback.' "
                     "For an information-only message, the information the caller asked to pass "
                     "on, in their words, with who they are and the organization they called "
                     "from. If no message was taken, one short line on what the caller wanted "
                     "and why no message was taken, for example 'Wanted a live person and "
                     "declined a callback.'; empty if the caller said nothing. "
                     "A caller who is looking for or shopping for insurance, or asked which "
                     "insurance is best: start with 'Shopping for insurance', for example "
                     "'Shopping for insurance; asked which plan is best for Manorville.' "
                     "A caller returning a call from the office: start with 'Returning a call "
                     "from the office', then anything the caller volunteered (who called, why), "
                     "for example 'Returning a call from the office; thinks it was about her "
                     "Aetna claim.' "
                     "A caller the agent could not hear, when it said \"Our team will call you "
                     "back at this number\": exactly 'Could not hear the caller, please call "
                     "back'. An automated call: 'Automated call', then what it was in a few "
                     "words, for example 'Automated call: survey recording.'",
                 "carrier":
                     "Insurance carrier and plan the caller asked about, including a plan or "
                     "program name the caller gave in answer to the employer or union question "
                     "(for example Medicare, Medicaid, personal, individual, marketplace, PPO or "
                     "HMO), combined with the carrier, for example 'Aetna Personal Medicare'. "
                     "Empty if none, and empty for a caller who is shopping for insurance "
                     "(plans the agent listed are not the caller's carrier).",
                 "employer_or_union":
                     "Employer or union the caller's plan comes through, if given. If the answer "
                     "to the employer or union question was a plan or program name (Medicare, "
                     "Medicaid, personal, individual, marketplace, a carrier name, PPO or HMO), it "
                     "is not an employer: record it in carrier and write 'self-purchased' here. "
                     "Empty if not given.",
                 "card_provider_phone":
                     "Provider phone number printed on the caller's insurance card, digits only. "
                     "The agent does not ask for it: empty unless the caller volunteered it and "
                     "confirmed the read-back."},
             # Prod-only enum choices (dev keeps POST_CALL_FIELDS' choices).
             "post_call_choices": {
                 "message_for": ["insurance_team", "treatment_coordinator",
                                 "surgical_coordinator", "front_desk", "none"],
                 "callback_preference": ["text", "call", "either", "not_asked"]},
             # Prod-only begin message; None = BEGIN_MESSAGE (dev). 2026-12-11: callers
             # have already heard the main line's greeting, so no "Thank you for calling".
             "begin_message": (
                 "This is Ava, the virtual assistant for the Pure Dental and Four Ever "
                 "Smile insurance team. How can I help you?"),
             # Prod-only fields, each inserted right after the named existing field.
             # Prod-only extra boosted keywords, appended to BOOSTED_KEYWORDS: "text" is
             # often transcribed as "next" in answer to the text-or-call question.
             "boosted_extra": ["text"],
             "post_call_extra": [
                 # 2026-12-23: only these post already closed. v20 took a caller's key
                 # press for a keypad menu and hung up: a key press is a person.
                 ("answered_from_knowledge_base",
                  {"type": "boolean", "name": "automated_call",
                   "description": "True only if the other side was clearly a recording, not a "
                                  "person: at least two separate scripted lines (a survey, a "
                                  "sales robocall, \"press or say\" options, or the same line "
                                  "repeated) with no reply to the agent's question, and the "
                                  "agent ended the call without a message. No callback is needed "
                                  "for it. False if the caller pressed any key (\"User pressed "
                                  "digit\"), said anything in reply to the agent, or there was "
                                  "only one scripted line. False for any real person, including "
                                  "one who was hard to hear. If unsure, false."}),
                 ("answered_from_knowledge_base",
                  {"type": "boolean", "name": "asked_for_person",
                   "description": "True if the caller asked to speak to a person at any point: "
                                  "an operator, a representative, someone live, a real person, "
                                  "a department, or someone by name. Also true if they only "
                                  "said they do not want to talk to an assistant. False "
                                  "otherwise, and false for an automated call."}),
                 ("message_taken",
                  {"type": "boolean", "name": "callback_requested",
                   "description": "True if the message asks for someone to call or text the "
                                  "caller back, including a caller the agent could not hear "
                                  "when it said the team will call back at this number, and a "
                                  "caller who gave no name but agreed to a callback. False "
                                  "for an automated call. False for an information-only message: the "
                                  "caller only passed on information (for example an insurance "
                                  "company representative, another office, a lab or a vendor), "
                                  "said they cannot be called back, or did not want a callback. "
                                  "False when no message was taken."}),
                 ("callback_number",
                  {"type": "string", "name": "date_of_birth",
                   "description": "Caller's date of birth as MM/DD/YYYY, as the caller said it "
                                  "(the agent does not read it back). If the agent re-asked the "
                                  "year, use the year from the caller's second answer. Empty only "
                                  "if never given, declined, or the year the caller gave is the "
                                  "current year or later."})]},
    "dev": {"state": "retell_dev_state.json", "prompt": "front_desk_prompt.md",
            "agent_name": "PD Front Desk v2 (dev)", "voice": "retell-Kate",
            "webhook_sink": DEV_WEBHOOK_SINK, "retention_days": None, "model_config": None,
            "reminder_trigger_ms": None, "pronunciation_dictionary": None,
            "interruption_sensitivity": None, "timezone": None,
            "default_dynamic_variables": None,
            "post_call_descriptions": {}, "post_call_extra": [], "boosted_extra": [],
            "post_call_choices": {}, "begin_message": None},
}
PROFILE = "prod"

SEED_TITLE = "SEED - delete before use"
SEED_TEXT = "Seed entry. Not insurance information."

AGENT_NAME = "PD Insurance QA v1 (test)"
BEGIN_MESSAGE = (
    "Thank you for calling Pure Dental, home of the Four Ever Smile. "
    "This is Ava, your virtual assistant. How may I help you?"
)


def begin_message():
    """This profile's begin message (prod has its own; dev uses BEGIN_MESSAGE)."""
    return PROFILES[PROFILE]["begin_message"] or BEGIN_MESSAGE


# The end_call tool. The previous wording ("...and the caller has nothing
# else") let the model ask "anything else?" and hang up in the same turn.
END_CALL_TOOL = {
    "type": "end_call",
    "name": "end_call",
    "description": "End the call. Call this only when your turn ends with Goodbye or Have a great day, "
                   "in the same turn as that closing. Never call it in a turn that asks anything, reads "
                   "back a number or asks the caller to confirm something - wait for their answer first - "
                   "and never while the caller has asked you to hold.",
}
# 2 minutes: callers go to find their insurance card. Reminder settings are
# Retell's (not set by this script); `show` prints them.
END_CALL_AFTER_SILENCE_MS = 120000

POST_CALL_FIELDS = [
    {"type": "boolean", "name": "message_taken",
     "description": "True if the agent took a callback message for anyone: the insurance team, the treatment coordinator or the surgical coordinator."},
    {"type": "string", "name": "caller_name",
     "description": "Caller's full name as given on the call. Empty if not given."},
    {"type": "string", "name": "callback_number",
     "description": "Callback phone number confirmed on the call, digits only. Empty if not given."},
    {"type": "string", "name": "office",
     "description": "Pure Dental office the caller named (Hauppauge, Manorville, Garden City, "
                    "Wading River, Totowa). Empty if not given."},
    {"type": "string", "name": "carrier",
     "description": "Insurance carrier or plan the caller asked about. Empty if none."},
    {"type": "string", "name": "employer_or_union",
     "description": "Employer or union the caller's plan comes through, if given. Empty if not given."},
    {"type": "string", "name": "group_number",
     "description": "Group number from the caller's insurance card, if given. Empty if not given."},
    {"type": "string", "name": "card_provider_phone",
     "description": "Provider phone number printed on the caller's insurance card, digits only, "
                    "if given. Empty if not given."},
    {"type": "enum", "name": "callback_preference", "choices": ["text", "call", "not_asked"],
     "description": "Whether the caller prefers a text or a call back."},
    {"type": "enum", "name": "message_for",
     "choices": ["insurance_team", "treatment_coordinator", "surgical_coordinator", "none"],
     "description": "Who the message is for. insurance_team: any question about insurance, "
                    "including what insurance will cover for any treatment, implants included. "
                    "surgical_coordinator: cost or treatment plan questions about a Four Ever "
                    "Smile or full-arch treatment the caller confirmed. treatment_coordinator: "
                    "cost or treatment plan questions about any other treatment, including a "
                    "single implant, crown or veneer. none: no message was taken."},
    {"type": "string", "name": "insurance_question",
     "description": "The caller's question in one or two sentences."},
    {"type": "boolean", "name": "answered_from_knowledge_base",
     "description": "True if the agent gave a substantive answer to the insurance question, "
                    "false if it said it did not have the information."},
]


def post_call_fields():
    """POST_CALL_FIELDS with this profile's description overrides applied and
    its extra fields inserted. Existing names, types and order never change."""
    over = PROFILES[PROFILE]["post_call_descriptions"]
    choices = PROFILES[PROFILE]["post_call_choices"]
    extra = PROFILES[PROFILE]["post_call_extra"]
    names = [f["name"] for f in POST_CALL_FIELDS]
    unknown = (set(over) | set(choices) | {after for after, _ in extra}) - set(names)
    assert not unknown, f"override or anchor for unknown field(s): {unknown}"
    assert not {f["name"] for _, f in extra} & set(names), "extra field name already exists"
    out = []
    for f in POST_CALL_FIELDS:
        g = {**f, "description": over[f["name"]]} if f["name"] in over else f
        if f["name"] in choices:
            assert f["type"] == "enum", f"choices override for non-enum field {f['name']}"
            g = {**g, "choices": choices[f["name"]]}
        out.append(g)
        out.extend(x for after, x in extra if after == f["name"])
    return out


# Supported for Retell Platform voices (the current voice, retell-Kate, is one): IPA and CMU, per
# docs.retellai.com/build/add-pronunciation. The array REPLACES the agent's dictionary.
PRONUNCIATION_DICTIONARY = [
    {"word": "Hauppauge", "alphabet": "ipa", "phoneme": "ˈhɔːpɒɡ"},
    {"word": "Manorville", "alphabet": "ipa", "phoneme": "ˈmænərvɪl"},
    {"word": "Totowa", "alphabet": "ipa", "phoneme": "ˈtoʊtəwə"},
]


def pronunciation_dictionary():
    """This profile's pronunciation dictionary (prod has its own; dev uses the constant)."""
    p = PROFILES[PROFILE]["pronunciation_dictionary"]
    return PRONUNCIATION_DICTIONARY if p is None else p


# The agent's voice, chosen in the dashboard (changed from retell-Brynne to
# retell-Kate on purpose, 2026-11-12). Recorded here only: update-agent never
# sends a voice, and create uses it as the default for RETELL_VOICE_ID.
CURRENT_VOICE = "retell-Kate"
# Speech-to-text: "accurate" over the default "fast" (latency). vocab_specialization
# and denoising_mode are deliberately NOT set (Retell defaults apply).
STT_MODE = "accurate"
BOOSTED_KEYWORDS = ["Pure Dental", "Four Ever Smile", "Hauppauge", "Manorville",
                    "Wading River", "Garden City", "Totowa",
                    "crown", "veneers", "implant", "dentures", "bridge", "filling",
                    "root canal", "cleaning", "whitening"]


def env(name, required=True, default=None):
    val = os.environ.get(name, default)
    if required and not val:
        sys.exit(f"missing environment variable {name}")
    return val


def call(method, path, body=None):
    req = urllib.request.Request(
        API + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {env('RETELL_API_KEY')}",
            "Content-Type": "application/json",
            "User-Agent": "pd-retell-insurance-setup/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        sys.exit(f"{method} {path} -> HTTP {e.code}: {e.read().decode(errors='replace')}")
    except urllib.error.URLError as e:
        sys.exit(f"{method} {path} -> network error: {e.reason}")


def model():
    m = env("RETELL_MODEL", required=False, default="gpt-4.1")
    if m.lower().startswith("claude"):
        sys.exit("refusing a Claude model: platform rule (PHI never reaches Claude) "
                 "applies to this agent from v1 so phase 2 needs no model swap")
    return m


def model_fields():
    """Create-time model settings: the profile's model_config, or the legacy
    top-level model (RETELL_MODEL, default gpt-4.1) at temperature 0."""
    mc = PROFILES[PROFILE]["model_config"]
    if mc is None:
        return {"model": model(), "model_temperature": 0}
    if str(mc["primary"]["model"]).lower().startswith("claude"):
        sys.exit("refusing a Claude model: platform rule (PHI never reaches Claude)")
    return {"model_config": mc}


def load_state():
    if not STATE.exists():
        sys.exit(f"no state file at {STATE}; run create first")
    return json.loads(STATE.read_text())


def is_seed(src):
    return src.get("type") == "text" and src.get("title") == SEED_TITLE


def print_sources(sources):
    if not sources:
        print("  (no sources)")
    for s in sources:
        label = s.get("title") or s.get("filename") or s.get("file_name") or s.get("url")
        print(f"  source_id={s.get('source_id')} type={s.get('type')} name={label!r}"
              + ("  <- SEED" if is_seed(s) else ""))


def kb_status(kb_id):
    kb = call("GET", f"/get-knowledge-base/{kb_id}")
    sources = kb.get("knowledge_base_sources") or []
    print(f"KB {kb_id}: name={kb.get('knowledge_base_name')!r} status={kb.get('status')} "
          f"auto_refresh={kb.get('enable_auto_refresh')} "
          f"max_chunk_size={kb.get('max_chunk_size')} min_chunk_size={kb.get('min_chunk_size')} "
          f"sources={len(sources)}")
    print_sources(sources)
    return kb


def paged(method, path, body=None, limit=1000):
    """Every item from a Retell paginated list endpoint ({items, has_more,
    pagination_key}). `limit` and `pagination_key` are QUERY parameters: checked live
    2026-11-18 on /v2/list-agents, a pagination_key in the JSON body is ignored and
    page 1 comes back again, so a body key would loop forever past one page.
    A response without `items` is an error, never an empty list."""
    out, key, seen = [], None, set()
    while True:
        q = {"limit": limit}
        if key:
            q["pagination_key"] = key
        d = call(method, path + "?" + urllib.parse.urlencode(q), body)
        if not isinstance(d, dict) or "items" not in d:
            sys.exit(f"{path} returned no 'items' - response shape changed; "
                     "not treating this as an empty list")
        out.extend(d.get("items") or [])
        if not d.get("has_more"):
            return out
        key = d.get("pagination_key")
        if not key:
            sys.exit(f"{path}: has_more without pagination_key")
        if key in seen:
            sys.exit(f"{path}: pagination_key repeated - stopping rather than looping")
        seen.add(key)


def list_agents():
    """POST /v2/list-agents (GET /list-agents was removed 2026-07-31)."""
    body = {"filter_criteria": {"channel": {"type": "string", "op": "eq", "value": "voice"}}}
    return paged("POST", "/v2/list-agents", body)


def list_phone_numbers():
    """POST /v2/list-phone-numbers, the documented replacement for GET /list-phone-numbers
    (removed with the 06/15/2026 legacy list endpoints). GET /v2/list-phone-numbers still
    works but Retell says not to use it for new code, and it was read one page only."""
    return paged("POST", "/v2/list-phone-numbers", {})


def list_agent_versions(agent_id):
    """GET /list-agent-versions/{agent_id}, the replacement for GET /get-agent-versions
    (removed 09/15/2026). Items: version, is_published, last_modification_timestamp."""
    return paged("GET", f"/list-agent-versions/{agent_id}", limit=1000)


def version_summary(versions):
    """(latest version, latest published version or None) from list_agent_versions."""
    nums = [v.get("version") for v in versions if isinstance(v.get("version"), int)]
    pub = [v.get("version") for v in versions
           if v.get("is_published") and isinstance(v.get("version"), int)]
    return (max(nums) if nums else None), (max(pub) if pub else None)


def preflight():
    agents = list_agents()
    print(f"key OK - {len(agents)} voice agent(s) via POST /v2/list-agents")
    for a in agents:
        print(f"  agent={a.get('agent_name')!r} voice_id={a.get('voice_id')} id={a.get('agent_id')}")
    kb_id = env("RETELL_KB_ID", required=False)
    if kb_id:
        kb = kb_status(kb_id)
        sources = kb.get("knowledge_base_sources") or []
        if kb.get("status") != "complete":
            print("WARNING: KB status is not 'complete'")
        if not sources:
            print("WARNING: KB has no sources - add the Google Doc in the dashboard")
        if any(is_seed(s) for s in sources):
            print("WARNING: KB still holds the seed source - run delete-seed")
        if not kb.get("enable_auto_refresh"):
            print("WARNING: auto-refresh is off - doc edits will not sync")
    else:
        print("RETELL_KB_ID not set - skipping KB check")


def create_kb():
    """Create the KB with the largest chunk size, so the whole plan list (about 3,300
    characters today) stays in one chunk and every answer sees the office headings.
    Chunk sizes are immutable after creation, so they go in this request. Retell refuses a
    KB with no source, so it is created with one seed text source; the Google Doc is added
    in the dashboard after, then delete-seed removes the seed.
    knowledge_base_texts is one form field holding a JSON array - the same encoding
    retell-sdk 4.42.0 produces."""
    boundary = "----pdretellkb7f3a9c"
    fields = {
        "knowledge_base_name": "PD Insurance Plans v1",
        "enable_auto_refresh": "true",
        "knowledge_base_texts": json.dumps([{"title": SEED_TITLE, "text": SEED_TEXT}]),
        "max_chunk_size": "6000",
        "min_chunk_size": "2000",
    }
    body = "".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
        for k, v in fields.items()
    ) + f"--{boundary}--\r\n"
    req = urllib.request.Request(
        API + "/create-knowledge-base",
        method="POST",
        data=body.encode(),
        headers={
            "Authorization": f"Bearer {env('RETELL_API_KEY')}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "pd-retell-insurance-setup/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            kb = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        sys.exit(f"POST /create-knowledge-base -> HTTP {e.code}: {e.read().decode(errors='replace')}")
    print(json.dumps({k: kb.get(k) for k in (
        "knowledge_base_id", "knowledge_base_name", "status",
        "max_chunk_size", "min_chunk_size", "enable_auto_refresh")}, indent=2))
    print("sources:")
    print_sources(kb.get("knowledge_base_sources") or [])
    print("Next: add the Google Doc to this KB in the Retell dashboard, set RETELL_KB_ID, "
          "then run delete-seed.")


def delete_seed():
    kb_id = env("RETELL_KB_ID")
    kb = call("GET", f"/get-knowledge-base/{kb_id}")
    seeds = [s for s in (kb.get("knowledge_base_sources") or []) if is_seed(s)]
    if not seeds:
        print("no seed source found")
    for s in seeds:
        call("DELETE", f"/delete-knowledge-base-source/{kb_id}/source/{s['source_id']}")
        print(f"deleted seed source {s['source_id']}")
    print("remaining:")
    kb_status(kb_id)


def create():
    if STATE.exists():
        sys.exit(f"{STATE} already exists - refusing to create a duplicate. "
                 "Use update-prompt, or delete the state file deliberately.")
    kb_id = env("RETELL_KB_ID", required=False)
    if not kb_id and PROFILE != "prod" and PROD_STATE.exists():
        kb_id = json.loads(PROD_STATE.read_text()).get("kb_id")
        print(f"RETELL_KB_ID not set - using prod's KB {kb_id}")
    if not kb_id:
        sys.exit("missing environment variable RETELL_KB_ID")
    voice_id = env("RETELL_VOICE_ID", required=False, default=CURRENT_VOICE)
    if PROFILES[PROFILE]["webhook_sink"]:
        voice_id = PROFILES[PROFILE]["voice"]  # dev: fixed, not taken from the environment
    kb = kb_status(kb_id)
    sources = kb.get("knowledge_base_sources") or []
    if any(is_seed(s) for s in sources):
        sys.exit("KB still holds the seed source - run delete-seed first")
    if not sources:
        sys.exit("KB has no source other than the seed - add the Google Doc first")
    if kb.get("status") != "complete":
        sys.exit("KB is not ready (needs status 'complete')")

    llm = call("POST", "/create-retell-llm", {
        "general_prompt": PROMPT.read_text(),
        "begin_message": begin_message(),
        "start_speaker": "agent",
        **model_fields(),
        "knowledge_base_ids": [kb_id],
        # The plan list is one small doc kept as a single chunk (see create-kb), so the
        # threshold is low: a short question scores poorly against a whole-list chunk.
        "kb_config": {"top_k": 3, "filter_score": 0.2},
        "general_tools": [END_CALL_TOOL],
        **llm_defaults(),
    })
    # Save the LLM id immediately so a failed agent create does not orphan it silently.
    state = {"llm_id": llm["llm_id"], "kb_id": kb_id}
    STATE.write_text(json.dumps(state, indent=2))
    print(f"created LLM {llm['llm_id']}")

    agent_body = {
        "agent_name": AGENT_NAME,
        "response_engine": {"type": "retell-llm", "llm_id": llm["llm_id"]},
        "voice_id": voice_id,
        "language": "en-US",
        "post_call_analysis_data": post_call_fields(),
        "data_storage_setting": "everything",  # test phase only; revisit before a number is attached
        "max_call_duration_ms": 600000,
        "end_call_after_silence_ms": END_CALL_AFTER_SILENCE_MS,
        "pronunciation_dictionary": pronunciation_dictionary(),
        "boosted_keywords": boosted_keywords(),
        "stt_mode": STT_MODE,
    }
    if PROFILES[PROFILE]["retention_days"] is not None:
        agent_body["data_storage_retention_days"] = PROFILES[PROFILE]["retention_days"]
    sink = PROFILES[PROFILE]["webhook_sink"]
    webhook = env("RETELL_WEBHOOK_URL", required=False)
    if sink:
        agent_body["webhook_url"] = sink
        agent_body["webhook_events"] = ["call_analyzed"]
        print(f"{PROFILE}: webhook_url set to the sink {sink} (no webhook is delivered)")
    elif webhook:
        agent_body["webhook_url"] = webhook
        agent_body["webhook_events"] = ["call_analyzed"]
    else:
        print("NOTE: RETELL_WEBHOOK_URL not set - the account-level webhook (if any) will receive events")
    agent = call("POST", "/create-agent", agent_body)
    state["agent_id"] = agent["agent_id"]
    STATE.write_text(json.dumps(state, indent=2))
    print(f"created agent {agent['agent_id']}")
    show()


def boosted_keywords():
    """BOOSTED_KEYWORDS plus this profile's extras, in that order, no duplicates."""
    out = list(BOOSTED_KEYWORDS)
    out += [k for k in PROFILES[PROFILE]["boosted_extra"] if k not in out]
    return out


def defaults_match(llm):
    """None locally = not managed (always a match); {} and a missing value are equal."""
    d = PROFILES[PROFILE]["default_dynamic_variables"]
    return d is None or (llm.get("default_dynamic_variables") or {}) == d


def show_live(state):
    """What real callers get: each phone number that routes inbound calls to this
    agent, the agent version it is pinned to, and that version compared with local.
    update-prompt and update-agent change the DRAFT; a number pinned to an older
    published version does not see those changes until it is re-published and re-pinned."""
    if "agent_id" not in state:
        return
    pins = []
    for n in list_phone_numbers():
        for ia in n.get("inbound_agents") or []:
            if ia.get("agent_id") == state["agent_id"]:
                pins.append((n.get("phone_number"), ia.get("agent_version"), ia.get("weight")))
    if not pins:
        print("LIVE: no phone number routes inbound calls to this agent")
        return
    local = PROMPT.read_text()
    for number, ver, weight in pins:
        a = call("GET", f"/get-agent/{state['agent_id']}?version={ver}")
        lv = (a.get("response_engine") or {}).get("version")
        llm = call("GET", f"/get-retell-llm/{state['llm_id']}?version={lv}")
        print(f"LIVE (what callers to {number} get):")
        print(json.dumps({
            "phone_number": number,
            "pinned_agent_version": ver,
            "weight": weight,
            "agent_version_is_published": a.get("is_published"),
            "llm_version": lv,
            "model_config": llm.get("model_config"),
            "live_prompt_matches_local_file": llm.get("general_prompt") == local,
            "live_prompt_chars": len(llm.get("general_prompt") or ""),
            "live_begin_message_matches_local": llm.get("begin_message") == begin_message(),
            "live_default_dynamic_variables": llm.get("default_dynamic_variables"),
            "live_default_dynamic_variables_match_local": defaults_match(llm),
            "live_post_call_fields_match_local":
                (a.get("post_call_analysis_data") or []) == post_call_fields(),
            "live_boosted_keywords_match_local": a.get("boosted_keywords") == boosted_keywords(),
            "live_webhook_url": a.get("webhook_url"),
            "live_reminder_trigger_ms": a.get("reminder_trigger_ms"),
            "live_reminder_max_count": a.get("reminder_max_count"),
            "live_end_call_after_silence_ms": a.get("end_call_after_silence_ms"),
            "live_pronunciation_dictionary": a.get("pronunciation_dictionary"),
            "live_interruption_sensitivity": a.get("interruption_sensitivity"),
            "live_enable_backchannel": a.get("enable_backchannel"),
            "live_timezone": a.get("timezone"),
        }, indent=2, ensure_ascii=False))


def llm_defaults():
    """{"default_dynamic_variables": ...} for this profile, or {} to leave it alone."""
    d = PROFILES[PROFILE]["default_dynamic_variables"]
    return {} if d is None else {"default_dynamic_variables": d}


def update_prompt():
    """Push the LLM-level settings defined in this file to the EXISTING LLM:
    the prompt file, the begin message and the end_call tool. The tool list
    is replaced as a whole, so END_CALL_TOOL must stay the only tool here
    unless more are added to this list."""
    state = load_state()
    call("PATCH", f"/update-retell-llm/{state['llm_id']}", {
        "general_prompt": PROMPT.read_text(),
        "begin_message": begin_message(),
        "general_tools": [END_CALL_TOOL],
        **llm_defaults(),
    })
    print(f"updated prompt, begin message and end_call tool on LLM {state['llm_id']}")
    show()


def update_agent():
    """Push the agent-level settings defined in this file (post-call fields,
    pronunciation dictionary, boosted keywords, stt_mode) to the EXISTING
    agent. Never creates an agent; the agent id comes from the state file.

    NEVER touches the voice: voice_id is not in the PATCH body (the voice is
    chosen in the dashboard - currently CURRENT_VOICE), and the voice is read
    before and after so an unexpected change is reported loudly."""
    state = load_state()
    if "agent_id" not in state:
        sys.exit("state file has no agent_id; nothing to update")
    agent_id = state["agent_id"]
    voice_before = call("GET", f"/get-agent/{agent_id}").get("voice_id")
    body = {
        "post_call_analysis_data": post_call_fields(),
        "pronunciation_dictionary": pronunciation_dictionary(),
        "boosted_keywords": boosted_keywords(),
        "stt_mode": STT_MODE,
        "end_call_after_silence_ms": END_CALL_AFTER_SILENCE_MS,
    }
    if PROFILES[PROFILE]["retention_days"] is not None:
        body["data_storage_retention_days"] = PROFILES[PROFILE]["retention_days"]
    if PROFILES[PROFILE]["reminder_trigger_ms"] is not None:
        body["reminder_trigger_ms"] = PROFILES[PROFILE]["reminder_trigger_ms"]
    if PROFILES[PROFILE]["interruption_sensitivity"] is not None:
        body["interruption_sensitivity"] = PROFILES[PROFILE]["interruption_sensitivity"]
    if PROFILES[PROFILE]["timezone"] is not None:
        body["timezone"] = PROFILES[PROFILE]["timezone"]
    if PROFILES[PROFILE]["webhook_sink"]:
        body["webhook_url"] = PROFILES[PROFILE]["webhook_sink"]
        body["webhook_events"] = ["call_analyzed"]
    assert "voice_id" not in body and "voice_model" not in body
    call("PATCH", f"/update-agent/{agent_id}", body)
    voice_after = call("GET", f"/get-agent/{agent_id}").get("voice_id")
    print(f"updated agent {agent_id} (voice untouched: {voice_before} -> {voice_after})")
    if voice_after != voice_before:
        print(f"WARNING: the voice CHANGED from {voice_before} to {voice_after}")
    if voice_after != CURRENT_VOICE:
        print(f"NOTE: the agent's voice is {voice_after}; this script records "
              f"{CURRENT_VOICE} as current - update CURRENT_VOICE if that was deliberate")
    show()


def show():
    state = load_state()
    print(f"profile={PROFILE} state={STATE.name} prompt={PROMPT.name}")
    print("DRAFT (what update-prompt and update-agent change; see LIVE below for callers):")
    llm = call("GET", f"/get-retell-llm/{state['llm_id']}")
    local = PROMPT.read_text()
    print(json.dumps({
        "llm_id": llm.get("llm_id"),
        "model": llm.get("model"),
        "model_config": llm.get("model_config"),
        "model_matches_local": (llm.get("model_config") == PROFILES[PROFILE]["model_config"])
            if PROFILES[PROFILE]["model_config"] is not None
            else llm.get("model") == env("RETELL_MODEL", required=False, default="gpt-4.1"),
        "start_speaker": llm.get("start_speaker"),
        "knowledge_base_ids": llm.get("knowledge_base_ids"),
        "kb_config": llm.get("kb_config"),
        "tools": [t.get("name") for t in (llm.get("general_tools") or [])],
        "begin_message": llm.get("begin_message"),
        "begin_message_matches_local": llm.get("begin_message") == begin_message(),
        "end_call_description": next((t.get("description") for t in (llm.get("general_tools") or [])
                                      if t.get("name") == "end_call"), None),
        "end_call_matches_local": next((t.get("description") for t in (llm.get("general_tools") or [])
                                        if t.get("name") == "end_call"), None) == END_CALL_TOOL["description"],
        "prompt_matches_local_file": llm.get("general_prompt") == local,
        "default_dynamic_variables": llm.get("default_dynamic_variables"),
        "default_dynamic_variables_match_local": defaults_match(llm),
        "prompt_chars": len(llm.get("general_prompt") or ""),
    }, indent=2))
    if "agent_id" in state:
        a = call("GET", f"/get-agent/{state['agent_id']}")
        print(json.dumps({
            "agent_id": a.get("agent_id"),
            "agent_name": a.get("agent_name"),
            "response_engine": a.get("response_engine"),
            "voice_id": a.get("voice_id"),
            "webhook_url": a.get("webhook_url"),
            "webhook_events": a.get("webhook_events"),
            "data_storage_setting": a.get("data_storage_setting"),
            "data_storage_retention_days": a.get("data_storage_retention_days"),
            "post_call_fields": [f.get("name") for f in (a.get("post_call_analysis_data") or [])],
            "message_for_choices": next((f.get("choices") for f in (a.get("post_call_analysis_data") or [])
                                         if f.get("name") == "message_for"), None),
            "post_call_fields_match_local": (a.get("post_call_analysis_data") or []) == post_call_fields(),
            "pronunciation_dictionary": a.get("pronunciation_dictionary"),
            "pronunciation_dictionary_matches_local":
                (a.get("pronunciation_dictionary") or []) == pronunciation_dictionary(),
            "boosted_keywords": a.get("boosted_keywords"),
            "boosted_keywords_match_local": a.get("boosted_keywords") == boosted_keywords(),
            # Speech-to-text settings, read-only here (not set by this script):
            "stt_mode": a.get("stt_mode"),
            "end_call_after_silence_ms": a.get("end_call_after_silence_ms"),
            # Reminder settings, read-only here (not set by this script):
            "reminder_trigger_ms": a.get("reminder_trigger_ms"),
            "reminder_max_count": a.get("reminder_max_count"),
            # Interruption / turn-taking (interruption_sensitivity set by update-agent
            # for prod; the rest read-only here, unset = Retell defaults):
            "interruption_sensitivity": a.get("interruption_sensitivity"),
            "interruption_sensitivity_matches_local":
                PROFILES[PROFILE]["interruption_sensitivity"] is None
                or a.get("interruption_sensitivity") == PROFILES[PROFILE]["interruption_sensitivity"],
            "responsiveness": a.get("responsiveness"),
            "enable_dynamic_responsiveness": a.get("enable_dynamic_responsiveness"),
            "enable_backchannel": a.get("enable_backchannel"),
            "backchannel_frequency": a.get("backchannel_frequency"),
            "custom_stt_config": a.get("custom_stt_config"),
            "vocab_specialization": a.get("vocab_specialization"),
            "denoising_mode": a.get("denoising_mode"),
            "timezone": a.get("timezone"),
            "timezone_matches_local": PROFILES[PROFILE]["timezone"] is None
                or a.get("timezone") == PROFILES[PROFILE]["timezone"],
            "is_published": a.get("is_published"),
            "version": a.get("version"),
        }, indent=2, ensure_ascii=False))
        sink = PROFILES[PROFILE]["webhook_sink"]
        if sink:
            ok = a.get("webhook_url") == sink
            print(f"dev webhook check: webhook_url is the sink: {ok}"
                  + ("" if ok else "  <-- WARNING: this agent may deliver webhooks"))
        latest, published = version_summary(list_agent_versions(state["agent_id"]))
        print(f"VERSIONS: latest (draft) = {latest}, latest published = {published}")
    show_live(state)
    kb_status(state["kb_id"])


COMMANDS = {"preflight": preflight, "create-kb": create_kb, "delete-seed": delete_seed,
            "create": create, "update-prompt": update_prompt, "update-agent": update_agent,
            "show": show}

def set_profile(name):
    global PROFILE, STATE, PROMPT, AGENT_NAME
    if name not in PROFILES:
        sys.exit(f"unknown profile {name!r}; choose from {', '.join(PROFILES)}")
    p = PROFILES[name]
    PROFILE = name
    STATE = HERE / p["state"]
    PROMPT = HERE / p["prompt"]
    AGENT_NAME = p["agent_name"]
    if not PROMPT.exists():
        sys.exit(f"prompt file {PROMPT} does not exist")


if __name__ == "__main__":
    args = sys.argv[1:]
    profile = "prod"
    if args[:1] == ["--profile"] and len(args) >= 2:
        profile, args = args[1], args[2:]
    elif args[:1] and args[0].startswith("--profile="):
        profile, args = args[0].split("=", 1)[1], args[1:]
    if len(args) != 1 or args[0] not in COMMANDS:
        sys.exit(__doc__)
    if profile != "prod" and args[0] in ("create-kb", "delete-seed"):
        sys.exit(f"{args[0]} manages the shared KB; run it without --profile")
    set_profile(profile)
    COMMANDS[args[0]]()
