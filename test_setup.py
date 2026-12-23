"""Offline tests for retell_insurance_setup.py's Retell list calls.

Run: python3 -m unittest test_setup   (no network, no key: `call` is replaced)
"""
import pathlib
import re
import unittest
import urllib.parse
from unittest import mock

import retell_insurance_setup as S

HERE = pathlib.Path(__file__).resolve().parent


class FakeCall:
    """Stands in for S.call; returns queued pages and records (method, path, query, body)."""

    def __init__(self, pages):
        self.pages = list(pages)
        self.seen = []

    def __call__(self, method, path, body=None):
        base, _, qs = path.partition("?")
        self.seen.append((method, base, dict(urllib.parse.parse_qsl(qs)), body))
        return self.pages.pop(0)


class TestPaged(unittest.TestCase):
    def test_follows_pagination_key_as_query_param(self):
        f = FakeCall([{"items": [1, 2], "has_more": True, "pagination_key": "k1"},
                      {"items": [3], "has_more": False}])
        with mock.patch.object(S, "call", f):
            self.assertEqual(S.paged("POST", "/v2/x", {"a": 1}), [1, 2, 3])
        self.assertEqual(f.seen[0][2], {"limit": "1000"})
        self.assertEqual(f.seen[1][2], {"limit": "1000", "pagination_key": "k1"})
        self.assertEqual([s[3] for s in f.seen], [{"a": 1}, {"a": 1}])

    def test_missing_items_is_an_error_not_empty(self):
        with mock.patch.object(S, "call", FakeCall([[{"version": 1}]])):
            with self.assertRaises(SystemExit):
                S.paged("GET", "/list-agent-versions/a")

    def test_has_more_without_key_stops(self):
        with mock.patch.object(S, "call", FakeCall([{"items": [], "has_more": True}])):
            with self.assertRaises(SystemExit):
                S.paged("GET", "/x")

    def test_repeated_key_stops(self):
        page = {"items": [1], "has_more": True, "pagination_key": "same"}
        with mock.patch.object(S, "call", FakeCall([page, page, page])):
            with self.assertRaises(SystemExit):
                S.paged("GET", "/x")


class TestReplacementEndpoints(unittest.TestCase):
    def test_phone_numbers_use_post_v2(self):
        f = FakeCall([{"items": [{"phone_number": "+15550000000"}], "has_more": False}])
        with mock.patch.object(S, "call", f):
            self.assertEqual(len(S.list_phone_numbers()), 1)
        self.assertEqual(f.seen[0][:2], ("POST", "/v2/list-phone-numbers"))

    def test_agent_versions_use_list_agent_versions(self):
        f = FakeCall([{"items": [{"version": 9, "is_published": True},
                                 {"version": 10, "is_published": False}],
                       "has_more": False}])
        with mock.patch.object(S, "call", f):
            vs = S.list_agent_versions("agent_x")
        self.assertEqual(f.seen[0][:2], ("GET", "/list-agent-versions/agent_x"))
        self.assertEqual(S.version_summary(vs), (10, 9))

    def test_version_summary_none_published(self):
        self.assertEqual(S.version_summary([{"version": 0, "is_published": False}]), (0, None))
        self.assertEqual(S.version_summary([]), (None, None))

    def test_agents_still_post_v2_with_voice_filter(self):
        f = FakeCall([{"items": [], "has_more": False}])
        with mock.patch.object(S, "call", f):
            S.list_agents()
        self.assertEqual(f.seen[0][:2], ("POST", "/v2/list-agents"))
        self.assertEqual(f.seen[0][3]["filter_criteria"]["channel"]["value"], "voice")

    def test_show_live_reads_numbers_through_post(self):
        f = FakeCall([{"items": [], "has_more": False}])
        with mock.patch.object(S, "call", f), mock.patch("builtins.print"):
            S.show_live({"agent_id": "agent_x", "llm_id": "llm_x"})
        self.assertEqual(f.seen[0][:2], ("POST", "/v2/list-phone-numbers"))


class TestNoRemovedEndpoint(unittest.TestCase):
    def test_source_calls_no_removed_or_legacy_path(self):
        src = (HERE / "retell_insurance_setup.py").read_text()
        calls = re.findall(r'call\(\s*"(?:GET|POST|PATCH|DELETE)",\s*f?"([^"?]+)', src)
        calls += re.findall(r'paged\(\s*"(?:GET|POST)",\s*f?"([^"?]+)', src)
        self.assertTrue(calls)
        for path in calls:
            self.assertFalse(re.match(r"/get-(chat-)?agent-versions", path), path)
            # every list-* call is versioned, except list-agent-versions (its replacement)
            if re.match(r"/list-", path):
                self.assertTrue(path.startswith("/list-agent-versions/"), path)
        self.assertNotIn('call("GET", "/v2/list-phone-numbers")', src)


# Spoken lines: every double-quoted string in the prompt and every "You:" line in
# the examples, plus the begin message and the end_call description.
BANNED = re.compile(
    r"not\s+in[-\s]network|out[-\s]of[-\s]network|"
    r"\b(?:don'?t|do\s+not|doesn'?t|does\s+not|we\s+aren'?t)\s+(?:participate|take|accept)|"
    # hedged network wording (2026-12-18): "most ... plans, but not all", "some plans", ...
    r"but\s+not\s+all|\bmost\b[^.?!\n]{0,40}\bplans\b|\bsome\s+plans\b|depending\s+on\s+(?:your|the)\s+plan",
    re.I)
NO_NETWORK_LINE = "Our team will check your plan and go over it with you."


def spoken_lines(prompt):
    quoted = re.findall(r'"([^"\n]+)"', prompt)
    you = [ln[4:].strip() for ln in prompt.splitlines() if ln.startswith("You:")]
    return quoted + you


class TestNoOutOfNetworkWording(unittest.TestCase):
    def setUp(self):
        S.set_profile("prod")
        self.prompt = S.PROMPT.read_text()

    def test_extractor_finds_lines(self):
        lines = spoken_lines(self.prompt)
        self.assertIn(NO_NETWORK_LINE, lines)
        self.assertTrue(any(l.startswith("No problem. Thanks, Dana.") for l in lines))

    def test_banned_regex_catches_variants(self):
        for s in ("We're not in network with that plan", "That plan is out-of-network",
                  "we don't take Fidelis", "We do not accept that", "we don't participate",
                  "We participate with most Blue Cross Blue Shield plans, but not all",
                  "We participate with some plans", "most Delta Dental plans",
                  "It's covered depending on your plan"):
            self.assertRegex(s, BANNED)
        self.assertNotRegex(NO_NETWORK_LINE, BANNED)
        self.assertNotRegex("Yes, we participate with Delta Dental.", BANNED)

    def test_no_banned_phrase_in_any_spoken_line(self):
        lines = spoken_lines(self.prompt) + [S.begin_message(), S.END_CALL_TOOL["description"]]
        hits = [l for l in lines if BANNED.search(l)]
        self.assertEqual(hits, [])

    def test_pressed_line_and_employer_rule_present(self):
        self.assertIn("\"I don't want to give you the wrong answer, so our team will confirm that "
                      "with you when they call.\"", self.prompt)
        self.assertIn("Healthplex HMO hears only the no-network-statement line", self.prompt)
        self.assertIn('answers "Medicare" to the employer question hears nothing about network status',
                      self.prompt)
        self.assertIn('"Happy to check. Which office do you go to, or plan to visit?"', self.prompt)


class TestAgreedWording(unittest.TestCase):
    def setUp(self):
        S.set_profile("prod")
        self.prompt = S.PROMPT.read_text()

    def test_clock_is_eastern(self):
        self.assertNotIn("{{current_time}}", self.prompt)
        self.assertGreaterEqual(self.prompt.count("{{current_time_America/New_York}}"), 2)

    def test_live_person_lines(self):
        for s in ("\"Our insurance team is out of the office, but they'll call you back. "
                  "Can I get your name?\"",
                  "\"It's so the team knows who to call back.\"",
                  '"Our team may have been trying to reach you. Can I get your name?"'):
            self.assertEqual(self.prompt.count(s), 1, s)
        self.assertNotIn("I'm sorry about that", self.prompt)
        self.assertNotIn("I'll make sure one of them", self.prompt)

    def test_end_call_description(self):
        d = S.END_CALL_TOOL["description"]
        self.assertIn("only when your turn ends with Goodbye or Have a great day", d)
        self.assertIn("Never call it in a turn that asks anything", d)


class TestUpdateAgentTimezone(unittest.TestCase):
    def test_prod_sends_timezone_and_never_voice(self):
        S.set_profile("prod")
        sent = []

        def fake(method, path, body=None):
            sent.append((method, path, body))
            return {"voice_id": S.CURRENT_VOICE}
        with mock.patch.object(S, "call", fake), \
                mock.patch.object(S, "load_state", return_value={"agent_id": "agent_x", "llm_id": "llm_x"}), \
                mock.patch.object(S, "show"), mock.patch("builtins.print"):
            S.update_agent()
        patch = [b for m, p, b in sent if m == "PATCH"]
        self.assertEqual(len(patch), 1)
        self.assertEqual(patch[0]["timezone"], "America/New_York")
        self.assertNotIn("voice_id", patch[0])
        self.assertNotIn("model", patch[0])
        self.assertFalse(any("publish" in p for m, p, b in sent))

    def test_dev_leaves_timezone_alone(self):
        self.assertIsNone(S.PROFILES["dev"]["timezone"])


class TestFirstV12CallFixes(unittest.TestCase):
    """Fixes from the first v12 call: wrong closing, stacked transition, re-asked item."""

    def setUp(self):
        S.set_profile("prod")
        self.prompt = S.PROMPT.read_text()

    def test_message_taken_once_name_and_number(self):
        self.assertIn("Once you have the caller's name and callback number, the message is taken.", self.prompt)
        self.assertIn('Never use the "just give us a call" line once you have a name and a callback number.',
                      self.prompt)
        self.assertIn("gave no name or no callback number may hear", self.prompt)
        self.assertNotIn("declined to leave details may hear", self.prompt)

    def test_neutral_line_never_after_in_network_answer(self):
        self.assertIn('never in a call where you said "Yes, we participate with...", not in the same '
                      'turn and not later', self.prompt)
        for line in spoken_lines(self.prompt):
            if "We participate" in line:
                self.assertNotIn("Our team will go over your plan and your options", line)

    def test_example_turns_at_most_two_sentences_plus_question(self):
        for line in spoken_lines(self.prompt):
            if not line.endswith("?") or line.startswith(("Do you know", "Is it")):
                continue
            sentences = [s for s in re.split(r"(?<=[.!])\s+", line) if s and not s.endswith("?")]
            self.assertLessEqual(len(sentences), 2, line)

    def test_no_reask_after_callback_request_or_decline(self):
        self.assertIn("if the caller answers with a callback request, or declines the item, never ask "
                      "that item again", self.prompt)
        self.assertIn("The employer, card and group number questions are optional: never ask any of "
                      "them twice.", self.prompt)
        self.assertIn("say this short line at most once per call", self.prompt)


class TestFrontDeskDob(unittest.TestCase):
    """Front desk messages ask for the date of birth once, as optional."""

    def setUp(self):
        S.set_profile("prod")
        self.prompt = S.PROMPT.read_text()
        start = self.prompt.index("## Front desk messages")
        self.fd = self.prompt[start:self.prompt.index("\n## ", start + 5)]

    def test_asked_once_as_optional_with_the_agreed_line(self):
        q = '"And your date of birth, so we can pull up your record?"'
        self.assertEqual(self.prompt.count(q), 1)
        self.assertIn(q, self.fd)
        self.assertIn("Never ask it twice and never say it is required.", self.fd)
        self.assertIn('calling for someone else, or is only passing on information, say "No problem."',
                      self.fd)
        self.assertIn('"What year were you born?"', self.fd, "the year check is kept")

    def test_no_longer_forbidden_for_front_desk(self):
        self.assertNotIn("never for a front desk message", self.prompt)
        self.assertNotIn("3. Do not ask for the date of birth", self.fd)

    def test_not_added_to_information_only_flow(self):
        start = self.prompt.index("## Information-only and third-party callers")
        info = self.prompt[start:self.prompt.index("\n## ", start + 5)]
        self.assertNotIn("pull up your record", info)
        self.assertIn("do not ask for a date of birth", info.lower(), "still excluded there")


class TestReviewFixesDec18(unittest.TestCase):
    """v13/v14 review fixes (2026-12-18)."""

    def setUp(self):
        S.set_profile("prod")
        self.p = S.PROMPT.read_text()

    def _section(self, title):
        i = self.p.index(title)
        return self.p[i:self.p.index("\n## ", i + 5)]

    def test_insurance_question_is_never_a_live_person_request(self):
        live = self._section("## Requests for a live person")
        self.assertIn('"Do you take Medicaid?"', live)
        self.assertIn("is never a request for a live person", live)
        self.assertIn("only when the caller explicitly asks to speak to someone", live)

    def test_named_person_stays_front_desk(self):
        fd = self._section("## Front desk messages")
        for s in ("even when the reason is insurance, a claim or coverage",
                  "do not ask which insurance they have", "Item 9 never applies here",
                  "which names no coordinator"):
            self.assertIn(s, fd)

    def test_short_numbers_are_never_read_back_and_no_end_call_after_a_question(self):
        self.assertIn("is never read back, not even in part", self.p)
        self.assertIn("Never end the call in a turn that reads back a number or asks anything.", self.p)
        d = S.END_CALL_TOOL["description"]
        self.assertIn("reads back a number", d)
        self.assertIn("Never call it in a turn that asks anything", d)

    def test_at_most_twice_and_no_name_reask(self):
        self.assertIn("Ask any item at most twice in the whole call, the office included", self.p)
        self.assertIn("Never ask for a name or a last name the caller has already answered", self.p)

    def test_parent_child_and_dob_acknowledgement(self):
        self.assertIn("the patient is the child", self.p)
        self.assertIn("Never insist on the caller's own date of birth", self.p)
        self.assertIn('"No problem." is only for a decline or a hesitation', self.p)

    def test_no_stacked_promise_and_no_transition_after_the_live_line(self):
        self.assertIn('never starts with "They\'ll call you back as soon as they can."', self.p)
        self.assertIn("After the live-person line, every later answer goes straight to the next question",
                      self.p)

    def test_shopping_split_and_no_carrier_question(self):
        self.assertIn('"Our team will go over the details with you. What\'s your full name?"', self.p)
        self.assertIn("never in the same turn as the carrier list", self.p)
        self.assertIn('never ask "Which insurance carrier and plan do you have?" of a caller who is '
                      "shopping", self.p)
        self.assertNotIn("I'll take a few details so they can reach out. What's your full name?", self.p)

    def test_closing_questions_fillers_and_surgical_coordinator(self):
        self.assertIn("say the goodbye only in a later turn, after they reply", self.p)
        self.assertIn('"Uh," or "Um,"', self.p)
        self.assertIn("For every message for the surgical coordinator", self.p)
        self.assertIn('"The coordinator will go over that with you at your consultation."', self.p)
        self.assertIn('say only "Are you still there?" once', self.p)


class TestReturnedCalls(unittest.TestCase):
    """Returned calls: the shortest path (2026-12-18)."""

    def setUp(self):
        S.set_profile("prod")
        self.p = S.PROMPT.read_text()
        i = self.p.index("## Returned calls")
        self.sec = self.p[i:self.p.index("\n## ", i + 5)]
        self.quoted = re.findall(r'"([^"\n]+)"', self.sec)

    def test_at_most_two_questions_on_the_path(self):
        # quoted only to forbid them: "What's it regarding?", "And your last name?"
        asks = [q for q in self.quoted if q.endswith("?") and q not in (
            "What's it regarding?", "And your last name?")]
        self.assertIn('never ask "And your last name?" here', self.sec)
        # the name question, and the number (caller-ID offer, or asking when there is none)
        self.assertEqual(asks, ["Our team may have been trying to reach you. Can I get your name?",
                                "I see you're calling from ... Is that the best number to reach you?",
                                "What's the best number to reach you?"])

    def test_none_of_the_excluded_questions_is_asked(self):
        spoken = [q for q in self.quoted if q != "What's it regarding?"]
        for bad in ("Which office", "date of birth", "Which insurance", "carrier", "employer",
                    "insurance card", "group number"):
            for q in spoken:
                self.assertNotIn(bad.lower(), q.lower(), q)
        self.assertIn('or "What\'s it regarding?"', self.sec, "listed only as never to ask")

    def test_closing_and_priority(self):
        self.assertIn('"Thanks, [the caller\'s first name]. I\'ll let the team know you called back. '
                      'Have a great day."', self.sec)
        self.assertIn('"Thanks. I\'ll let the team know you called back. Have a great day."', self.sec)
        self.assertIn("takes priority over Requests for a live person", self.sec)
        live = self.p[self.p.index("## Requests for a live person"):]
        self.assertIn("follows Returned calls instead, even if they also asked for a person", live)
        self.assertIn("10. A caller who is returning a call", self.p)
        self.assertNotIn("Can I get your name so the right person calls you back?", self.p)
        self.assertIn("by mistake", self.sec)

    def test_post_call_fields_route_and_request(self):
        f = {x["name"]: x for x in S.post_call_fields()}
        self.assertIn("A caller returning a call from the office", f["message_for"]["description"])
        self.assertIn("-> insurance_team", f["message_for"]["description"])
        self.assertIn("'Returning a call from the office'", f["insurance_question"]["description"])


class TestNetworkOnlyWhenAsked(unittest.TestCase):
    """Network commentary only when asked; plain yes or the check line (2026-12-18)."""

    def setUp(self):
        S.set_profile("prod")
        self.p = S.PROMPT.read_text()

    def test_no_hedged_wording_anywhere(self):
        for s in ("but not all", "We participate with most", "most Delta Dental plans",
                  "will check yours for you"):
            self.assertNotIn(s, self.p)

    def test_the_rule(self):
        self.assertIn("say anything about network status only when the caller explicitly asked", self.p)
        self.assertIn("the carrier is just one of the details, say nothing about network", self.p)
        self.assertIn('Say only "Yes, we participate with CARRIER."', self.p)
        self.assertIn("No hedge, no \"but\", nothing about the team checking.", self.p)
        self.assertIn('"Our team will check your plan and go over it with you."', self.p)
        self.assertIn("or a Hauppauge or Garden City caller - is the no-network-statement case", self.p)
        self.assertIn("never ask it twice", self.p)
        self.assertIn("never ask it of a caller who did not ask whether we take their plan", self.p)

    def test_examples(self):
        you = [ln for ln in self.p.splitlines() if ln.startswith("You: ")]
        self.assertIn("You: Yes, we participate with Blue Cross Blue Shield. What's your full name?", you)
        self.assertIn("You: Our team will check your plan and go over it with you. What's your full name?",
                      you)


class TestLivePersonOnly(unittest.TestCase):
    """Live-person callers: name, number, reason, closing (2026-12-18)."""

    def setUp(self):
        S.set_profile("prod")
        p = S.PROMPT.read_text()
        i = p.index("## Requests for a live person")
        self.sec = p[i:p.index("\n## ", i + 5)]

    def test_reason_is_always_next(self):
        self.assertIn('your next question is always "What\'s it regarding?", unless the caller already '
                      "gave a reason", self.sec)

    def test_no_intake_for_a_person_only_caller(self):
        self.assertIn("no office, date of birth, insurance, employer, card or group number questions, "
                      "whatever the reason is", self.sec)
        self.assertIn('A reason such as "benefits", "my insurance", "coverage" or a claim is not that '
                      "question: close after the reason, with no network statement", self.sec)
        self.assertIn("for a caller who asked only for a person, skip the office and date of birth "
                      "questions in item 2 there", self.sec)

    def test_interruptions_during_the_line(self):
        self.assertIn('"How much?"', self.sec)
        self.assertIn("answer it or acknowledge it in a few words before your next question", self.sec)


ACK_OPENER = re.compile(r"^(Got it|Okay|OK|Alright|All right|Perfect|Great|Sure|No problem|Thank you|"
                        r"Thanks(?!, (?:[A-Z]\w*|\[the caller's first name\])\.))\b", re.I)


class TestFewerAcknowledgements(unittest.TestCase):
    """Item 11 (2026-12-18): no default "Got it."; at most one opener per dialogue."""

    def setUp(self):
        S.set_profile("prod")
        self.p = S.PROMPT.read_text()

    def _dialogues(self):
        i = self.p.index("## Example of the pacing to follow")
        sec = self.p[i:]
        out, cur = [], []
        for ln in sec.splitlines():
            if ln.startswith("You: "):
                cur.append(ln[5:])
            elif not ln.startswith("Caller: ") and cur:
                out.append(cur)
                cur = []
        if cur:
            out.append(cur)
        return out

    def test_examples_have_at_most_one_opener_and_never_two_in_a_row(self):
        dialogues = self._dialogues()
        self.assertGreaterEqual(len(dialogues), 2)
        for d in dialogues:
            flags = [bool(ACK_OPENER.match(x)) for x in d]
            self.assertLessEqual(sum(flags), 1, d)
            self.assertFalse(any(a and b for a, b in zip(flags, flags[1:])), d)

    def test_the_closing_thanks_is_not_an_opener(self):
        self.assertIsNone(ACK_OPENER.match("Thanks, Dana. Our insurance team will call you back."))
        self.assertIsNotNone(ACK_OPENER.match("Got it. Which office do you go to?"))
        self.assertIsNotNone(ACK_OPENER.match("Thanks. What's your date of birth?"))

    def test_the_rule(self):
        # 2026-12-23: no opener before a question at all (was: at most one).
        self.assertIn('A question never starts with "Got it", "Okay", "Alright", "Perfect", "Great" '
                      'or "Sure", and never with "Thanks" or "Thank you"', self.p)
        self.assertIn("Ask each question directly", self.p)
        for gone in ("At most one short acknowledgment", "By default, no acknowledgment at all",
                     'at most a "Got it."', "acknowledge briefly or not at all",
                     "Use natural transitions", '"Sure, billing."'):
            self.assertNotIn(gone, self.p)
        self.assertNotIn('use a single word such as "Okay" or "Got it"', self.p)
        self.assertNotIn('"Okay. Thank you for calling Pure Dental. Goodbye."', self.p)

    def test_no_spoken_line_starts_with_got_it(self):
        for q in spoken_lines(self.p):
            self.assertFalse(q.startswith("Got it") and len(q) > len("Got it."), q)


if __name__ == "__main__":
    unittest.main()


class TestCallerNameField(unittest.TestCase):
    """2026-12-22: the caller's own name only - never the person asked for,
    an office, a carrier or a company; empty if not given."""

    def test_prod_caller_name_description(self):
        import retell_insurance_setup as s
        old = s.PROFILE
        try:
            s.PROFILE = "prod"
            (f,) = [f for f in s.post_call_fields() if f["name"] == "caller_name"]
        finally:
            s.PROFILE = old
        d = f["description"]
        self.assertEqual(f["type"], "string")
        for want in ("OWN first and last name", "Never the name of the person they asked for",
                     "never an office", "insurance carrier", "a company",
                     "Empty if the caller did not give their own name"):
            self.assertIn(want, d)


class TestHolidays(unittest.TestCase):
    """2026-12-23: every office closed Fri Dec 25, 2026 and Fri Jan 1, 2027;
    Dec 24 and Dec 31 are normal full days."""

    def setUp(self):
        S.set_profile("prod")
        self.p = S.PROMPT.read_text()
        i = self.p.index("## Office hours and addresses")
        self.hours = self.p[i:self.p.index("\n## ", i + 5)]
        i = self.p.index("## Requests for a live person")
        self.live = self.p[i:self.p.index("\n## ", i + 5)]

    def test_both_holidays_closed_all_day(self):
        self.assertIn("every office is closed all day on Friday, December 25, 2026 (Christmas Day) "
                      "and on Friday, January 1, 2027 (New Year's Day)", self.hours)

    def test_the_days_either_side_are_normal(self):
        self.assertIn("Thursday, December 24 and Thursday, December 31 are normal full days, "
                      "8 AM to 7 PM", self.hours)
        self.assertNotIn("December 26", self.p)
        self.assertNotIn("January 2", self.p)

    def test_hours_answer_names_the_holidays_then_regular_hours(self):
        self.assertIn("say we are closed on Christmas Day and New Year's Day, then give the regular "
                      "hours for the office they asked about", self.hours)
        self.assertIn("You do not know any other holiday hours", self.hours)
        self.assertNotIn("You do not know holiday hours", self.p)

    def test_live_person_line_is_out_of_office_all_day_on_a_holiday(self):
        self.assertIn("8 AM to 7 PM, except the holidays under Office hours and addresses, say "
                      "\"Our insurance team is with other patients, but they'll call you back.", self.live)
        self.assertIn("and all day on Christmas Day, December 25, 2026, and New Year's Day, "
                      "January 1, 2027, say \"Our insurance team is out of the office, but "
                      "they'll call you back.", self.live)


class TestRecordingsAndCannotHear(unittest.TestCase):
    """2026-12-23: robocalls end at once with no message; at most two
    requests to repeat in a row, then the call ends by caller ID."""

    def setUp(self):
        S.set_profile("prod")
        p = S.PROMPT.read_text()
        i = p.index("## Recordings and callers you cannot hear")
        self.sec = p[i:p.index("\n## ", i + 5)]
        self.p = p

    def test_recordings_end_with_no_message(self):
        self.assertIn('say only "Thank you for calling Pure Dental. Goodbye." and end the call in '
                      'the same turn: take no message and ask nothing else.', self.sec)
        for sign in ("a survey", '"press" or "say"', "a sales or marketing robocall",
                     "the same line repeated word for word"):
            self.assertIn(sign, self.sec)
        self.assertIn("A real person who is hard to hear", self.sec)
        self.assertIn("is not a recording", self.sec)

    def test_at_most_twice_then_the_two_closings(self):
        self.assertIn('never say "I didn\'t quite catch that"', self.sec)
        self.assertIn("more than twice in a row", self.sec)
        self.assertIn("On the third miss in a row, end the call", self.sec)
        self.assertIn('"I\'m having trouble hearing you. Our team will call you back at this '
                      'number. Goodbye."', self.sec)
        self.assertIn('"I\'m having trouble hearing you. Please try calling us again. Goodbye."',
                      self.sec)
        self.assertIn("exactly a plus sign, 1 and 10 digits", self.sec)
        self.assertIn("Never ask the caller to repeat more than twice in a row", self.p)
        # both closings end with Goodbye, so the end_call tool's rule allows them
        self.assertIn("Goodbye", S.END_CALL_TOOL["description"])

    def test_post_call_fields(self):
        f = {x["name"]: x for x in S.post_call_fields()}
        self.assertEqual(f["automated_call"]["type"], "boolean")
        self.assertIn("No callback is needed", f["automated_call"]["description"])
        self.assertIn("False for any real person", f["automated_call"]["description"])
        self.assertIn("False for an automated call", f["message_taken"]["description"])
        self.assertIn("Could not hear the caller, please call back",
                      f["insurance_question"]["description"])
        self.assertIn("could not hear", f["message_for"]["description"])
        self.assertIn("could not hear", f["callback_requested"]["description"])
        names = [x["name"] for x in S.post_call_fields()]
        self.assertEqual(names[-2:], ["automated_call", "asked_for_person"],
                         "added last; no existing field moves")


class TestNoOpenersAndPersonOnly(unittest.TestCase):
    """2026-12-23: questions never start with an opener; benefits/coverage is
    not a network question; person-only callers get no office question; no
    filler before hours."""

    FORBIDDEN = re.compile(r"^(Got it|Okay|OK|Alright|All right|Perfect|Great|Sure)\b", re.I)

    def setUp(self):
        S.set_profile("prod")
        self.p = S.PROMPT.read_text()
        self.ex = self.p[self.p.index("## Example of the pacing to follow"):]

    def test_no_example_question_starts_with_an_opener(self):
        for line in self.ex.splitlines():
            if line.startswith("You: ") and "?" in line:
                self.assertIsNone(self.FORBIDDEN.match(line[5:]), line)

    def test_the_third_example_has_no_opener_at_all(self):
        third = self.ex[self.ex.index("A third example"):]
        you = [l[5:] for l in third.splitlines() if l.startswith("You: ")]
        self.assertGreaterEqual(len(you), 4)
        for line in you:
            self.assertIsNone(ACK_OPENER.match(line), line)
            self.assertFalse(line.startswith("No problem"), line)
        self.assertIn("What's it regarding?", you)
        self.assertFalse(any("office" in l.lower() or "date of birth" in l.lower() for l in you))

    def test_no_got_it_left_in_the_prompt_except_the_rule(self):
        self.assertEqual(self.p.count('"Got it"'), 1)
        self.assertNotIn('"Got it."', self.p)

    def test_benefits_or_coverage_is_not_a_network_question(self):
        self.assertIn('A reason such as "benefits", "my insurance", "my coverage", "coverage" or "a '
                      'question about my plan" is not asking whether we take their plan: make no '
                      'network statement at all, neither "Yes, we participate with..." nor the '
                      "no-network-statement line", self.p)

    def test_hours_start_with_the_hours(self):
        self.assertIn("Start an hours answer with the hours themselves", self.p)
        self.assertIn('Never start it with "Well," "So," "Okay," or any other filler.', self.p)
        self.assertIn('Never start a turn with a filler word such as "Well,"', self.p)


class TestShortLivePersonLine(unittest.TestCase):
    """2026-12-23 (agreed with the owner): the live-person line is shorter,
    with no apology, and the repeat-request line is "They'll call you back
    as soon as they can." at most once."""

    IN_HOURS = ("\"Our insurance team is with other patients, but they'll call you back. "
                "Can I get your name?\"")
    OUT = ("\"Our insurance team is out of the office, but they'll call you back. "
           "Can I get your name?\"")

    def setUp(self):
        S.set_profile("prod")
        self.p = S.PROMPT.read_text()
        i = self.p.index("## Requests for a live person")
        self.live = self.p[i:self.p.index("\n## ", i + 5)]

    def test_the_two_lines_and_when(self):
        self.assertIn("8 AM to 7 PM, except the holidays under Office hours and addresses, say "
                      + self.IN_HOURS, self.live)
        self.assertIn("all day on Christmas Day, December 25, 2026, and New Year's Day, "
                      "January 1, 2027, say " + self.OUT, self.live)
        self.assertEqual(self.p.count(self.OUT), 1)

    def test_nothing_before_or_after_and_no_apology(self):
        self.assertIn('Say the line exactly as written and add nothing before or after it: '
                      'no "I\'m sorry", no acknowledgment and no extra sentence', self.live)
        self.assertIn('The live-person line has no apology', self.p)
        for old in ("I'm sorry, our insurance team", "right now. One of them",
                    "One of them will call you back", "This apology is the one",
                    'the "I\'m sorry" in that line is the one apology'):
            self.assertNotIn(old, self.p, old)

    def test_name_already_given_asks_the_next_item(self):
        self.assertIn('If you already have their full name, replace "Can I get your name?" with '
                      'the next needed item', self.live)

    def test_repeat_request_line(self):
        line = '"They\'ll call you back as soon as they can."'
        self.assertIn('say only ' + line + ' and go on with your next required item in the same '
                      'turn; say this short line at most once per call.', self.live)
        self.assertIn('Otherwise say ' + line + ' if you have not said that short line yet', self.p)

    def test_example_call_uses_the_new_line(self):
        ex = self.p[self.p.index("A third example"):]
        self.assertIn("You: Our insurance team is with other patients, but they'll call you back. "
                      "Can I get your name?\nCaller:", ex)
        self.assertNotIn("sorry", ex.lower())


class TestKeyPressRecordingAndNameRefused(unittest.TestCase):
    """2026-12-23: v20 took a caller's key press for a recording and hung up.
    These check the instructions Ava gets, not the model's behaviour."""

    def setUp(self):
        S.set_profile("prod")
        self.p = S.PROMPT.read_text()
        def sec(h):
            i = self.p.index(h)
            return self.p[i:self.p.index("\n## ", i + 5)]
        self.rec = sec("## Recordings and callers you cannot hear")
        self.live = sec("## Requests for a live person")
        self.f = {x["name"]: x["description"] for x in S.post_call_fields()}

    def test_key_press_during_the_greeting(self):
        self.assertIn("always means a person. Never treat it as a recording and never end the call "
                      "because of it, at any point in the call, including during or right after "
                      'the greeting. Say only "How can I help you?" and wait.', self.rec)
        self.assertIn("Never decide that a call is a recording during the greeting or in your "
                      "first turn after it", self.rec)

    def test_key_press_mid_call(self):
        self.assertIn("continue with whatever is still missing and never ask again for anything "
                      "they already gave", self.rec)
        self.assertIn("digits pressed in answer to your question for a phone number are their "
                      "answer", self.rec)

    def test_one_scripted_line_only_is_not_a_recording(self):
        self.assertIn("After the first scripted line, say only \"How can I help you?\" and wait.",
                      self.rec)
        self.assertIn("If you are not sure, treat the caller as a person.", self.rec)
        self.assertIn("only one scripted line", self.f["automated_call"])

    def test_a_real_survey_needs_two_lines_and_no_reply(self):
        self.assertIn("only after at least two separate scripted lines, in two separate turns, "
                      "with your question in between and no reply to it", self.rec)
        self.assertIn("at least two separate scripted lines", self.f["automated_call"])

    def test_keypad_menu_is_no_sign_anywhere(self):
        for text in (self.p, *self.f.values()):
            self.assertNotIn("keypad menu", text)
        self.assertIn("False if the caller pressed any key", self.f["automated_call"])

    def test_name_refused_then_number_accepted(self):
        self.assertIn("do not end the call and do not ask for the name again. Make one offer, once "
                      "per call.", self.live)
        self.assertIn('say only "Can our team call you back at this number?" Otherwise say only '
                      '"What\'s the best number to reach you?"', self.live)
        self.assertIn('close with "Thanks. Our insurance team will call you back as soon as they '
                      'can. Have a great day."', self.live)
        self.assertIn("a callback for the insurance team without a name", self.live)
        self.assertIn("agreed to be called back", self.f["message_taken"])
        self.assertIn("agreed to a callback -> insurance_team", self.f["message_for"])
        self.assertIn("agreed to a callback", self.f["callback_requested"])
        self.assertIn("Can our team", self.f["callback_number"])

    def test_both_refused(self):
        self.assertIn('Only if they decline this offer too, say only "Thank you for calling Pure '
                      'Dental. Goodbye."', self.live)

    def test_no_other_rule_ends_the_call_at_the_refused_name(self):
        self.assertNotIn("If the caller refuses to leave a message or says they only want a live "
                         "person, do not push", self.p)
        self.assertNotIn("Everyone else, including a caller who wanted a live person or", self.p)
        self.assertGreaterEqual(self.p.count("callback offer"), 4)
