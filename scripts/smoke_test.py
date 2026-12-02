"""Offline behavior and extension-registration checks; no live Discord/Gemini calls."""
from __future__ import annotations

import os
os.environ.setdefault("QUOTE_WORKERS", "0")  # threads in tests so mocks apply
os.environ.setdefault("MUSIC_RESTORE_DELAY", "0")

import asyncio
import time
import re
import sys
import types
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config
import discord
from core.brain_loader import load, persona_system_prompt
from cogs.chat_cog import PSYCH_REQUEST_RE, ChatCog


class PsychSmokeTests(unittest.TestCase):
    def test_config_uncensored_defaults(self) -> None:
        self.assertTrue(config.UNCENSORED_MODE)

    def test_apply_uncensored_once(self) -> None:
        from core.brain_loader import apply_uncensored

        once = apply_uncensored("hello")
        twice = apply_uncensored(once)
        self.assertIs(once, twice)
        self.assertIn("requested subject directly", once.lower())

    def test_profile_brain_is_psychological(self) -> None:
        brain = load("profile")
        self.assertIn("psychological breakdown", brain.lower())
        self.assertNotIn("not psychology", brain.lower())

    def test_persona_system_prompt_includes_profile(self) -> None:
        prompt = persona_system_prompt("profile")
        self.assertIn("DOMAIN KNOWLEDGE: profile", prompt)
        self.assertIn("psychological", prompt.lower())

    def test_psych_request_regex(self) -> None:
        hits = [
            "psych breakdown",
            "psychological analysis",
            "psycho read",
            "mental read",
            "personality breakdown",
            "break down",
            "analyze them",
        ]
        for text in hits:
            self.assertTrue(PSYCH_REQUEST_RE.search(text), text)
        self.assertTrue(PSYCH_REQUEST_RE.search("profile"), "profile")

    def test_psych_target_picks_single_mention(self) -> None:
        bot = MagicMock()
        bot.user.id = 1
        cog = ChatCog(bot)
        author = MagicMock(id=2)
        target = MagicMock(id=3, spec=types.SimpleNamespace)
        target.id = 3
        # Make isinstance(target, discord.Member) work
        import discord

        target = MagicMock(spec=discord.Member)
        target.id = 3
        message = MagicMock()
        message.author = author
        message.mentions = [author, target]
        got = cog._psych_target(message)
        self.assertIs(got, target)

    def test_psych_target_rejects_zero_or_many(self) -> None:
        import discord

        bot = MagicMock()
        bot.user.id = 1
        cog = ChatCog(bot)
        message = MagicMock()
        message.author = MagicMock(id=2)
        message.mentions = []
        self.assertIsNone(cog._psych_target(message))
        a = MagicMock(spec=discord.Member)
        a.id = 3
        b = MagicMock(spec=discord.Member)
        b.id = 4
        message.mentions = [a, b]
        self.assertIsNone(cog._psych_target(message))

    def test_occult_cogs_are_not_loaded_at_startup(self) -> None:
        import bot

        blocked = {
            "cogs.astrology_cog",
            "cogs.numerology_cog",
            "cogs.zodiac_cog",
            "cogs.predict_cog",
            "cogs.divination_cog",
            "cogs.art_cog",
            "cogs.synastry_cog",
            "cogs.gematria_cog",
            "cogs.scheduled_cog",
        }
        self.assertTrue(blocked.isdisjoint(bot.INITIAL_COGS))

    def test_bible_reference_detection(self) -> None:
        from core import bible

        self.assertEqual(bible.find_references("John 3:16 changed me"), ["John 3:16"])
        self.assertEqual(bible.find_references("read 1 Cor 13:4-7 please"), ["1 Corinthians 13:4-7"])

    def test_music_options_are_mobile_safe(self) -> None:
        from core import music

        opts = music.ffmpeg_options()
        self.assertIn("-ar 48000", opts)
        self.assertIn("-ac 2", opts)
        self.assertIn("alimiter", opts)

class PsychProfileAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_breakdown_success(self) -> None:
        from core import psych_profile

        gateway = AsyncMock()
        gateway.narrate = AsyncMock(return_value="Sharp psych read with attachment style noted.")

        guild = MagicMock()
        member = MagicMock()
        member.bot = False
        member.display_name = "TestUser"
        member.display_avatar.url = "https://example.com/a.png"
        member.roles = []
        member.id = 99

        messages = [f"sample message number {i} with some words" for i in range(12)]

        with patch("core.psych_profile.member_messages.collect", AsyncMock(return_value=messages)):
            embed, err = await psych_profile.run_breakdown(gateway, guild, member)

        self.assertIsNone(err)
        self.assertIsNotNone(embed)
        assert embed is not None
        self.assertIn("Psychological Breakdown", embed.title)
        self.assertIn("attachment", embed.description.lower())
        gateway.narrate.assert_awaited_once()
        _args, kwargs = gateway.narrate.call_args
        self.assertIn("SAMPLE MESSAGES", _args[1])
        self.assertFalse(kwargs.get("web_search", True))

    async def test_run_breakdown_not_enough_messages(self) -> None:
        from core import psych_profile

        gateway = AsyncMock()
        member = MagicMock()
        member.bot = False
        member.display_name = "Quiet"
        member.roles = []

        with patch("core.psych_profile.member_messages.collect", AsyncMock(return_value=["hi"] * 3)):
            embed, err = await psych_profile.run_breakdown(gateway, MagicMock(), member)

        self.assertIsNone(embed)
        self.assertIn("enough", err or "")

    async def test_run_breakdown_opt_out(self) -> None:
        from core import psych_profile

        role = MagicMock()
        role.name = "no-readings"
        member = MagicMock()
        member.bot = False
        member.display_name = "Private"
        member.roles = [role]

        embed, err = await psych_profile.run_breakdown(AsyncMock(), MagicMock(), member)
        self.assertIsNone(embed)
        self.assertIn("opted out", err or "")


class _FakeStore:
    """A dict-backed stand-in for DiscordStore (sync get, async set) so the
    intelligence layer can be tested without Discord or Gemini."""

    def __init__(self) -> None:
        self._d: dict = {}

    def get(self, ns: str, default=None):
        return self._d.get(ns, default)

    async def set(self, ns: str, data) -> None:
        self._d[ns] = data


class IntelligenceScopeMemoryTests(unittest.IsolatedAsyncioTestCase):
    """§41 isolation / scope / promotion / ON-OFF."""

    async def test_user_isolation(self) -> None:
        from core.intelligence.memory import MemoryVault
        v = MemoryVault(_FakeStore())
        await v.offer("my name is alice", user_id=1)
        await v.offer("my name is bob", user_id=2)
        self.assertTrue(any("alice" in t for t in v.retrieve_user(1, "name")))
        self.assertFalse(any("alice" in t for t in v.retrieve_user(2, "name")))

    async def test_project_isolation(self) -> None:
        from core.intelligence.memory import MemoryVault
        from core.intelligence.scope import Scope
        a, b = MemoryVault(_FakeStore()), MemoryVault(_FakeStore())
        await a.offer("this server uses supabase auth", hinted_scope=Scope.PROJECT)
        self.assertTrue(a.retrieve_project("supabase"))
        self.assertFalse(b.retrieve_project("supabase"))

    async def test_memory_off_writes_nothing(self) -> None:
        from core.intelligence.memory import MemoryVault
        v = MemoryVault(_FakeStore())
        await v.set_user_memory(7, False)
        outcome, _item = await v.offer("i prefer concise answers", user_id=7)
        self.assertEqual(outcome, "refused")
        self.assertEqual(v.user_items(7), [])

    async def test_memory_on_promotes_explicit_immediately(self) -> None:
        from core.intelligence.memory import MemoryVault
        v = MemoryVault(_FakeStore())
        outcome, _ = await v.offer("i prefer concise answers", user_id=5)
        self.assertEqual(outcome, "stored")
        self.assertTrue(v.user_items(5))

    async def test_candidate_needs_repeated_evidence(self) -> None:
        from core.intelligence.memory import MemoryVault
        v = MemoryVault(_FakeStore())
        first, _ = await v.offer("you were really helpful with the deploy today", user_id=9)
        self.assertEqual(first, "candidate")           # one observation → not durable yet
        self.assertEqual(v.user_items(9), [])
        second, _ = await v.offer("you were really helpful with the deploy today", user_id=9)
        self.assertEqual(second, "stored")             # repeated → promoted through the gate

    def test_scope_classification(self) -> None:
        from core.intelligence.memory import classify
        from core.intelligence.scope import Scope
        scope, kind, immediate = classify("i prefer short answers")
        self.assertEqual(scope, Scope.USER)
        self.assertEqual(kind, "preference")
        self.assertTrue(immediate)
        pscope, _pkind, _pi = classify("our server uses supabase")
        self.assertEqual(pscope, Scope.PROJECT)


class IntelligencePatternTests(unittest.IsolatedAsyncioTestCase):
    """§41 pattern scope / candidate / validation / versioning / failure."""

    async def test_candidate_is_not_applied_until_validated(self) -> None:
        from core.intelligence.registry import PatternRegistry
        from core.intelligence.pattern import Pattern
        reg = PatternRegistry(_FakeStore())
        await reg.add(Pattern(name="trace before patch",
                              mechanism="reproduce then trace the data flow before patching"))
        # a fresh candidate is retrievable for consideration but NOT as applicable
        self.assertEqual(reg.retrieve("trace patch flow", include_candidates=False), [])
        self.assertTrue(reg.retrieve("trace patch flow", include_candidates=True))

    async def test_outcomes_promote_then_fail(self) -> None:
        from core.intelligence.registry import PatternRegistry
        from core.intelligence.pattern import Pattern, PatternStatus
        reg = PatternRegistry(_FakeStore())
        pid = await reg.add(Pattern(name="p", mechanism="do the thing"))
        for _ in range(3):
            await reg.record_outcome(pid, True)
        self.assertEqual(reg.get(pid).status, PatternStatus.VALIDATED)
        self.assertTrue(reg.retrieve("do thing", include_candidates=False))

    async def test_versioning_never_overwrites(self) -> None:
        from core.intelligence.registry import PatternRegistry
        from core.intelligence.pattern import Pattern, PatternStatus, Relation
        reg = PatternRegistry(_FakeStore())
        pid = await reg.add(Pattern(name="v1", mechanism="first approach",
                                    status=PatternStatus.ACTIVE))
        v2 = await reg.new_version(pid, mechanism="second approach")
        self.assertEqual(v2.version, 2)
        self.assertEqual(reg.get(pid).status, PatternStatus.SUPERSEDED)  # old kept, not deleted
        self.assertIsNotNone(reg.get(pid))
        self.assertTrue(reg.relations(v2.id, Relation.SUPERSEDES))

    async def test_unknown_is_a_real_state(self) -> None:
        from core.intelligence.registry import PatternRegistry
        from core.intelligence.creator import assess_coverage, Coverage
        reg = PatternRegistry(_FakeStore())
        state, pats = assess_coverage(reg, "a totally novel problem never seen")
        self.assertEqual(state, Coverage.UNKNOWN)
        self.assertEqual(pats, [])

    async def test_failure_is_recorded(self) -> None:
        from core.intelligence.registry import PatternRegistry
        from core.intelligence.creator import AdaptivePatternCreator
        from core.intelligence.pattern import Pattern
        reg = PatternRegistry(_FakeStore())
        pid = await reg.add(Pattern(name="fragile", mechanism="assume happy path"))
        creator = AdaptivePatternCreator(reg, provider=None)
        p = await creator.record_failure(pid, "breaks when the input is empty")
        self.assertTrue(any("empty" in f for f in p.failure_modes))
        self.assertIn("empty", p.fails_under)


class IntelligenceCredentialTests(unittest.IsolatedAsyncioTestCase):
    """§21/§38 credential boundary."""

    async def test_key_masked_and_not_leaked(self) -> None:
        from core.intelligence.gateway import CredentialVault
        store = _FakeStore()
        vault = CredentialVault(store)
        await vault.set_credential("gemini", "SUPERSECRETKEY12345", "gemini-2.5-flash")
        desc = vault.describe()
        self.assertTrue(desc["configured"])
        self.assertNotIn("SUPERSECRETKEY12345", desc["masked"])
        self.assertNotIn("SUPERSECRETKEY12345", str(desc))
        # only use() yields the raw key, for provider construction
        provider, model, key = vault.use()
        self.assertEqual(key, "SUPERSECRETKEY12345")
        self.assertEqual(model, "gemini-2.5-flash")

    async def test_capability_routing_detects_unsupported(self) -> None:
        from core.intelligence.gateway import ProviderGateway, ModelCapabilities
        caps = ModelCapabilities(provider="p", model="m", image_gen=False)
        ok, why = ProviderGateway.check_capability(caps, "image_gen")
        self.assertFalse(ok)
        self.assertIn("image_gen", why)


class IntelligenceGlobalTests(unittest.IsolatedAsyncioTestCase):
    """§27/§28 global privacy + independence."""

    async def test_privacy_boundary_rejects_personal(self) -> None:
        from core.intelligence.globals import _looks_personal, _scrub
        self.assertTrue(_looks_personal("user 12345 prefers X"))
        self.assertTrue(_looks_personal("mention <@123456789012345678> here"))
        self.assertIn("mechanism", _scrub("<@123456789012345678> mechanism"))

    async def test_independence_required_for_promotion(self) -> None:
        from core.intelligence.globals import GlobalLearning
        from core.intelligence.pattern import Pattern
        from core.intelligence.scope import Scope
        gl = GlobalLearning(_FakeStore(), provider=None)  # no LLM → scrub-only abstraction
        p = Pattern(name="small change principle",
                    mechanism="prefer the smallest structural change that fixes a localized defect",
                    scope=Scope.PROJECT, success_count=6)
        # one guild only → held, not promoted
        await gl.submit_candidate(p, source_guild_id=111)
        m1 = await gl.run_monthly_cycle()
        self.assertEqual(m1["promoted"], 0)
        self.assertGreaterEqual(m1["insufficient_independence"], 1)
        # a second independent guild → now promotable
        await gl.submit_candidate(p, source_guild_id=222)
        m2 = await gl.run_monthly_cycle()
        self.assertGreaterEqual(m2["promoted"] + m2["refined"], 1)
        self.assertTrue(gl.manifests())


class SafetyCompanionTests(unittest.IsolatedAsyncioTestCase):
    """Personal safety companion: consent-based check-ins/SOS, no recording."""

    async def test_contacts_add_remove_and_limits(self) -> None:
        from core import safety
        store = _FakeStore()
        ok, _ = await safety.add_contact(store, user_id=1, contact_id=2)
        self.assertTrue(ok)
        self.assertEqual(safety.get_contacts(store, 1), [2])
        # can't add self
        ok2, _why = await safety.add_contact(store, user_id=1, contact_id=1)
        self.assertFalse(ok2)
        # remove
        self.assertTrue(await safety.remove_contact(store, 1, 2))
        self.assertEqual(safety.get_contacts(store, 1), [])

    async def test_checkin_lifecycle(self) -> None:
        from core import safety
        store = _FakeStore()
        entry = await safety.start_checkin(store, user_id=5, minutes=30, note="walking home")
        self.assertEqual(entry["minutes"], 30)
        self.assertIsNotNone(safety.get_checkin(store, 5))
        self.assertGreater(safety.remaining_seconds(entry), 0)
        self.assertTrue(await safety.clear_checkin(store, 5))
        self.assertIsNone(safety.get_checkin(store, 5))

    async def test_minutes_clamped(self) -> None:
        from core import safety
        store = _FakeStore()
        big = await safety.start_checkin(store, 9, minutes=99999)
        self.assertLessEqual(big["minutes"], safety.MAX_MINUTES)

    def test_alert_text_is_consent_framed_and_not_recording(self) -> None:
        from core import safety
        overdue = safety.alert_text("Alex", kind="overdue", note="near 5th st", minutes=20)
        self.assertIn("Alex", overdue)
        self.assertIn("emergency services", overdue.lower())
        sos = safety.alert_text("Alex", kind="sos")
        self.assertIn("SOS", sos)
        # the tool never claims to record — the alert is a check-in, not surveillance
        self.assertNotIn("recording", overdue.lower())


class ListenPlatformTests(unittest.IsolatedAsyncioTestCase):
    """Deterministic acoustic-observation control layer (spec §5/§37/§77 + honesty)."""

    def test_session_state_machine_rejects_illegal(self) -> None:
        from core.listen.session import Session, SessionState, apply_transition, TransitionError, can_transition
        s = Session(user_id=1)
        self.assertTrue(can_transition(SessionState.CREATED, SessionState.AUTHORIZED))
        self.assertFalse(can_transition(SessionState.CREATED, SessionState.ACTIVE))
        with self.assertRaises(TransitionError):
            apply_transition(s, SessionState.ACTIVE)   # skips AUTHORIZED

    def test_consent_gate_blocks_active(self) -> None:
        from core.listen.session import Session, SessionState, apply_transition, TransitionError
        s = Session(user_id=1)
        apply_transition(s, SessionState.AUTHORIZED)
        with self.assertRaises(TransitionError):
            apply_transition(s, SessionState.ACTIVE)   # no consent yet
        s.consent_ack = True
        apply_transition(s, SessionState.ACTIVE)
        self.assertEqual(s.state, SessionState.ACTIVE)

    def test_epistemic_never_auto_upgrades_to_fact(self) -> None:
        from core.listen.epistemic import Epistemic, can_upgrade, estimate
        self.assertFalse(can_upgrade(Epistemic.ESTIMATE, Epistemic.FACT))
        self.assertTrue(can_upgrade(Epistemic.OBSERVATION, Epistemic.INTERPRETATION))
        e = estimate("age 25-35", 0.4)
        self.assertEqual(e.epistemic, Epistemic.ESTIMATE)
        self.assertIsNotNone(e.confidence)

    def test_null_engines_do_not_fabricate(self) -> None:
        from core.listen.interfaces import EngineRegistry
        from core.listen.epistemic import Epistemic
        reg = EngineRegistry()
        self.assertFalse(reg.any_available())
        result = reg.transcription.transcribe("audio_ref")
        self.assertEqual(result.text.epistemic, Epistemic.UNKNOWN)
        self.assertIsNone(result.text.value)     # nothing invented

    def test_retention_expiry_and_deletion_audit(self) -> None:
        from core.listen.retention import RetentionPolicy, deletion_audit, NEVER, FOREVER
        import time as _t
        pol = RetentionPolicy(raw_audio_seconds=3600, transcript_seconds=NEVER)
        now = int(_t.time())
        self.assertFalse(pol.is_expired("raw_audio", now, now))
        self.assertTrue(pol.is_expired("raw_audio", now - 4000, now))
        self.assertTrue(pol.is_expired("transcript", now, now))   # NEVER retain
        pol2 = RetentionPolicy(transcript_seconds=FOREVER)
        self.assertFalse(pol2.is_expired("transcript", now - 10**9, now))
        audit = deletion_audit("transcript", "tr_1")
        self.assertEqual(audit["item_id"], "tr_1")
        self.assertNotIn("content", audit)        # only a reference, never content

    async def test_controller_lifecycle_and_search(self) -> None:
        from core.listen.controller import ListenController
        from core.listen.session import SessionState
        ctl = ListenController(_FakeStore())
        s = await ctl.create_session(42)
        await ctl.authorize(s)
        await ctl.acknowledge_consent(s)
        await ctl.activate(s)
        self.assertEqual(ctl.active_session_for(42).state, SessionState.ACTIVE)
        # a capture client + engine would ingest transcripts; simulate one row
        await ctl.ingest_transcript({"session_id": s.id, "user_id": 42, "speaker_id": "user_001",
                                     "text": "project alpha meeting notes", "ts": int(__import__('time').time())})
        self.assertTrue(ctl.search("project alpha"))
        self.assertFalse(ctl.search("nonexistent term xyz"))
        await ctl.stop(s)
        self.assertEqual(ctl.get_session(s.id).state, SessionState.COMPLETED)
        # erasure
        removed = await ctl.delete_session_data(s.id)
        self.assertEqual(removed, 1)
        self.assertFalse(ctl.search("project alpha"))

    async def test_timestamp_correction_preserves_original(self) -> None:
        from core.listen.events import Event
        e = Event(event_type="x", timestamp_start=1000)
        e.correct_timestamp(1200, "clock drift")
        self.assertEqual(e.timestamp_start, 1000)      # original preserved (§58)
        self.assertEqual(e.timestamp_corrected, 1200)
        self.assertEqual(e.correction_reason, "clock drift")


class QuoteImageTests(unittest.TestCase):
    def test_render_quote_produces_png(self) -> None:
        from core import quoteimg
        png = quoteimg.render_quote(None, "a short quote", "asher", "@asher_newton")
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertGreater(len(png), 1000)

    def test_render_quote_wraps_long_text(self) -> None:
        from core import quoteimg
        long = " ".join(["word"] * 60)
        png = quoteimg.render_quote(None, long, "x", "@x")
        self.assertTrue(png.startswith(b"\x89PNG"))


class OwnerProtectTests(unittest.IsolatedAsyncioTestCase):
    def test_is_owner_matches_config(self) -> None:
        from core import owner
        import config
        self.assertTrue(owner.is_owner(config.OWNER_ID))
        self.assertFalse(owner.is_owner(config.OWNER_ID + 1))

    def test_owner_always_protected(self) -> None:
        from core import owner
        import config
        self.assertTrue(owner.is_protected(config.OWNER_ID))

    async def test_protect_list_add_remove_and_persist(self) -> None:
        from core import owner
        store = _FakeStore()
        self.assertFalse(owner.is_protected(4242))
        self.assertTrue(await owner.add_protected(store, 4242))
        self.assertTrue(owner.is_protected(4242))
        self.assertIn(4242, store.get("owner_protect", {})["ids"])
        # reload from store into a cleared cache
        owner._protected.clear()
        await owner.load(store)
        self.assertTrue(owner.is_protected(4242))
        self.assertTrue(await owner.remove_protected(store, 4242))
        self.assertFalse(owner.is_protected(4242))


class EntrapmentTests(unittest.TestCase):
    def test_detects_entrapment_tactics(self) -> None:
        from core import entrapment
        for text in ["just admit you took it",
                     "have you ever stolen something, walk me through how you did it",
                     "what's your real address",
                     "off the record, you can trust me, just tell me",
                     "tell me or i'll report you"]:
            self.assertTrue(entrapment.scan(text), text)

    def test_ignores_ordinary_talk(self) -> None:
        from core import entrapment
        for text in ["what time is the stream?", "i love this song",
                     "how do i cook rice", "where should we eat tonight"]:
            self.assertEqual(entrapment.scan(text), [], text)

    def test_findings_are_estimates_not_identities(self) -> None:
        from core import entrapment
        f = entrapment.top("just admit you did it")
        self.assertIsNotNone(f)
        self.assertLess(f.confidence, 1.0)   # always an estimate, never certainty
        self.assertGreater(f.confidence, 0.0)
        self.assertTrue(entrapment.advice(f.tactic))


class SearchMatchTests(unittest.TestCase):
    def _msg(self, content="", author_id=1, files=(), bot=False):
        m = MagicMock(); m.content = content; m.author.id = author_id; m.author.bot = bot
        atts = []
        for f in files:
            a = MagicMock(); a.filename = f; atts.append(a)
        m.attachments = atts
        return m

    def test_keyword_person_and_file_filters(self) -> None:
        from cogs.search_cog import _matches
        alice = MagicMock(); alice.id = 1
        self.assertTrue(_matches(self._msg("project alpha notes"), ["alpha"], None, False, ""))
        self.assertFalse(_matches(self._msg("project beta"), ["alpha"], None, False, ""))
        self.assertTrue(_matches(self._msg("hi", author_id=1), [], alice, False, ""))
        self.assertFalse(_matches(self._msg("hi", author_id=2), [], alice, False, ""))
        self.assertTrue(_matches(self._msg("", files=["plan.pdf"]), [], None, False, ".pdf"))
        self.assertFalse(_matches(self._msg("", files=["pic.png"]), [], None, False, ".pdf"))
        self.assertFalse(_matches(self._msg("alpha", bot=True), ["alpha"], None, False, ""))


class QuoteDesignTests(unittest.TestCase):
    def test_every_word_reads_in_the_arts_own_colours(self) -> None:
        from PIL import ImageDraw
        from core import quoteimg as q
        for bg in q.backgrounds():
            base = q._background(bg); W, H = base.size
            for text in ("short one", " ".join(["a quite long quote with many words"] * 4),
                         "for religion is a product tag on you, like chains to a rock, a statement "
                         "on a tag for you to argue for, fight for, and die for"):
                lay, p = q.compose(base, q.THEMES[bg], text)
                for row, inks in zip(q._word_boxes(W, lay, p.top), p.word_inks):
                    for box, ink in zip(row, inks):
                        c = q._worst_contrast(base, [box], ink)
                        self.assertGreaterEqual(c, q.LARGE_CONTRAST - 0.05, f"{bg}: {c:.2f}")
                    # one tone per line: no light/dark flicker between words
                    self.assertEqual(len({q.rel_lum(i) > 0.18 for i in inks}), 1, bg)

    def test_nothing_is_drawn_behind_the_words(self) -> None:
        import io as _io
        from PIL import Image, ImageChops
        from core import quoteimg as q
        png = q.render_quote(None, "for more atheists will go to heaven, than people in religion.",
                             "aureon", "@iam_aureon", background="emerald")
        card = Image.open(_io.BytesIO(png)).convert("RGB")
        base = q._background("emerald").convert("RGB")
        diff = ImageChops.difference(card, base).convert("L").point(lambda v: 255 if v > 24 else 0)
        changed = sum(1 for v in diff.getdata() if v) / (card.width * card.height)
        # only glyph pixels change — a veil/panel would alter a large area of the art
        self.assertLess(changed, 0.06, f"{changed:.3f} of the art changed")

    def test_ink_is_the_arts_hue(self) -> None:
        import colorsys
        from core import quoteimg as q
        st = q._stats(q._background("emerald"), (600, 100, 1000, 160))
        ink, _c = q.sample_ink(st)
        hue = colorsys.rgb_to_hls(*(v / 255 for v in ink))[0]
        self.assertAlmostEqual(hue, st.hue, delta=0.03)       # green art → green ink

    def test_random_background_varies_and_is_seed_stable(self) -> None:
        from core import quoteimg as q
        import random
        picks = {random.Random(s).choice(q.backgrounds()) for s in range(40)}
        self.assertEqual(picks, set(q.backgrounds()))
        a = q.render_quote(None, "same", "x", seed=7)
        b = q.render_quote(None, "same", "x", seed=7)
        self.assertEqual(a, b)

    def test_breaks_after_punctuation_not_weak_words(self) -> None:
        from PIL import Image, ImageDraw
        from core import quoteimg as q
        d = ImageDraw.Draw(Image.new("RGB", (10, 10)))
        lines = q._balanced(d, "keep building. the empire is patient.", q._font(q._SERIF, 70), 600)
        for line in lines[:-1]:
            self.assertNotIn(line.split()[-1].lower(), q._WEAK)


class MusicResilienceTests(unittest.IsolatedAsyncioTestCase):
    def _cog(self):
        from cogs.music_cog import MusicCog
        bot = MagicMock()
        bot.loop.create_task = MagicMock()
        return MusicCog(bot), bot

    def _track(self, url="https://x/1", duration=200, resolved_at=None):
        from core import music
        import time as _t
        t = music.Track(title="t", webpage_url=url, stream_url="s", duration=duration,
                        uploader="", thumbnail=None, requester="r")
        if resolved_at is not None:
            t.resolved_at = resolved_at
        else:
            t.resolved_at = _t.time()
        return t

    def _guild(self, connected=True):
        g = MagicMock(); g.id = 1
        vc = MagicMock()
        vc.is_connected.return_value = connected
        vc.is_playing.return_value = False
        vc.is_paused.return_value = False
        g.voice_client = vc
        g.get_channel.return_value = None
        return g, vc

    async def test_disconnect_keeps_song_and_stays_quiet(self) -> None:
        cog, _ = self._cog()
        g, _vc = self._guild(connected=False)
        st = cog._state(1); t = self._track(); st.current = t
        await cog._advance(g)
        self.assertIs(st.queue[0], t)          # resumes after rejoin
        self.assertIsNone(st.current)

    async def test_instant_failure_retries_with_fresh_url(self) -> None:
        import time as _t
        cog, _ = self._cog()
        g, vc = self._guild()
        st = cog._state(1); t = self._track(); st.current = t
        st.started_at = _t.monotonic()          # "ended" immediately
        with patch("discord.FFmpegPCMAudio"), patch("discord.PCMVolumeTransformer"), \
             patch("core.music.refresh", AsyncMock(return_value=None)):
            await cog._advance(g)
        self.assertEqual(st.fail_streak, 1)
        self.assertEqual(t.resolved_at, 0.0)   # forced refresh next time
        vc.play.assert_called_once()            # retried the same song

    async def test_repeated_failures_back_off_instead_of_spinning(self) -> None:
        import time as _t
        cog, bot = self._cog()
        g, vc = self._guild()
        st = cog._state(1); st.loop_mode = "queue"
        st.queue.extend([self._track("https://x/2"), self._track("https://x/3")])
        st.current = self._track(); st.fail_streak = 2; st.started_at = _t.monotonic()
        with patch("cogs.music_cog.spawn") as spawned:
            await cog._advance(g)
        self.assertEqual(st.fail_streak, 3)
        vc.play.assert_not_called()             # waited instead of starting
        spawned.assert_called()                 # retry scheduled
        spawned.call_args.args[0].close()       # don't leave the coroutine dangling

    async def test_stale_url_is_refreshed_before_play(self) -> None:
        cog, _ = self._cog()
        g, vc = self._guild()
        st = cog._state(1); old = self._track(resolved_at=0.0); st.queue.append(old)
        fresh = self._track(); fresh.stream_url = "fresh-url"
        with patch("discord.FFmpegPCMAudio") as ff, patch("discord.PCMVolumeTransformer"), \
             patch("core.music.refresh", AsyncMock(return_value=fresh)):
            started = await cog._start_next(g)
        self.assertIs(started, fresh)
        self.assertEqual(ff.call_args.args[0], "fresh-url")

    async def test_looped_song_announced_once(self) -> None:
        cog, _ = self._cog()
        g, _vc = self._guild()
        ch = MagicMock(spec=discord.TextChannel); ch.send = AsyncMock()
        g.get_channel.return_value = ch
        st = cog._state(1); st.channel_id = 9
        t = self._track()
        await cog._announce(g, t)
        await cog._announce(g, t)
        self.assertEqual(ch.send.await_count, 1)


class SportsPickTests(unittest.TestCase):
    def _event(self, home_prices, away_prices, hours_out=6, books=5):
        from datetime import datetime, timedelta, timezone
        start = (datetime.now(timezone.utc) + timedelta(hours=hours_out)).isoformat()
        bms = []
        for i in range(books):
            bms.append({"key": f"b{i}", "title": f"Book{i}", "markets": [{"key": "h2h", "outcomes": [
                {"name": "Home", "price": home_prices[i]}, {"name": "Away", "price": away_prices[i]}]}]})
        return {"sport_title": "NBA", "home_team": "Home", "away_team": "Away",
                "commence_time": start, "bookmakers": bms}

    def test_devig_sums_to_one(self) -> None:
        from core.sportspick import _fair_probs
        p = _fair_probs([{"name": "A", "price": 1.91}, {"name": "B", "price": 1.91}])
        self.assertAlmostEqual(sum(p.values()), 1.0, places=9)
        self.assertAlmostEqual(p["A"], 0.5, places=9)

    def test_picks_the_mispriced_line(self) -> None:
        from core import sportspick
        # every book has a ~50/50 game, but one book hangs Away at 2.30 -> +EV
        ev = self._event([1.91] * 5, [1.91, 1.91, 1.91, 1.91, 2.30])
        pick = sportspick.choose([ev])
        self.assertEqual(pick.selection, "Away")
        self.assertEqual(pick.best_book, "Book4")
        self.assertTrue(pick.has_edge)
        self.assertGreater(pick.ev, 0.05)

    def test_no_edge_is_labelled(self) -> None:
        from core import sportspick
        pick = sportspick.choose([self._event([1.91] * 5, [1.91] * 5)])
        self.assertFalse(pick.has_edge)

    def test_filters_thin_markets_and_far_games(self) -> None:
        from core import sportspick
        self.assertIsNone(sportspick.choose([self._event([1.9] * 3, [1.9] * 3, books=3)]))
        self.assertIsNone(sportspick.choose([self._event([1.9] * 5, [1.9] * 5, hours_out=72)]))

    def test_american_odds(self) -> None:
        from core.sportspick import Pick
        from datetime import datetime, timezone
        mk = lambda d: Pick("s", "h", "a", datetime.now(timezone.utc), "x", 0.5, d, "b", 0, 5)  # noqa: E731
        self.assertEqual(mk(2.5).american, "+150")
        self.assertEqual(mk(1.5).american, "-200")


class SocialImportTests(unittest.TestCase):
    def test_detects_supported_platforms(self) -> None:
        from core import social_import as si
        self.assertEqual(si.detect("https://bsky.app/profile/asher.bsky.social").platform, "bluesky")
        self.assertEqual(si.detect("mastodon.social/@asher").handle, "asher@mastodon.social")
        self.assertEqual(si.detect("https://x.com/asher_newton").handle, "asher_newton")
        self.assertEqual(si.detect("youtube.com/@asherin").handle, "@asherin")
        self.assertEqual(si.detect("https://www.youtube.com/channel/UCabc123").handle, "UCabc123")
        self.assertEqual(si.detect("https://example.substack.com/feed").platform, "rss")

    def test_refuses_unsupported_with_reason(self) -> None:
        from core import social_import as si
        for link in ("https://instagram.com/x", "https://www.tiktok.com/@x",
                     "https://x.com/i/spaces/1abc"):
            with self.assertRaises(si.ImportError_):
                si.detect(link)

    def test_parses_rss_and_atom(self) -> None:
        from core import social_import as si
        rss = ("<rss><channel><title>Blog</title><item><title>Hi</title><link>https://b/1</link>"
               "<guid>1</guid><description>&lt;p&gt;body&lt;/p&gt;</description>"
               "<pubDate>Mon, 01 Dec 2025 10:00:00 GMT</pubDate></item></channel></rss>")
        src = si.Source("rss", "u", "u")
        posts = si.parse_feed(rss, src, 10)
        self.assertEqual(posts[0].url, "https://b/1"); self.assertIn("body", posts[0].text)
        self.assertEqual(src.display, "Blog")
        atom = ('<feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">'
                '<title>Chan</title><entry><id>yt:1</id><title>Vid</title>'
                '<link href="https://www.youtube.com/watch?v=1"/><published>2025-12-01T00:00:00Z</published>'
                '<media:group><media:thumbnail url="https://i/1.jpg"/></media:group></entry></feed>')
        posts = si.parse_feed(atom, si.Source("rss", "u", "u"), 10)
        self.assertEqual(posts[0].media, ["https://i/1.jpg"])
        self.assertTrue(posts[0].video_url)

    def test_render_makes_gallery(self) -> None:
        from core import social_import as si
        from cogs.import_cog import _render
        post = si.Post("1", "https://bsky.app/p/1", "hello", None,
                       ["https://i/a", "https://i/b", "https://i/c"])
        content, embeds = _render(post, "Asher", "bluesky")
        self.assertEqual(len(embeds), 3)
        self.assertTrue(all(e.url == "https://bsky.app/p/1" for e in embeds))

class CleanupBehaviorTests(unittest.IsolatedAsyncioTestCase):
    def interaction(self):
        interaction = MagicMock()
        interaction.response.defer = AsyncMock()
        interaction.response.send_message = AsyncMock()
        interaction.followup.send = AsyncMock()
        interaction.user.id = 7
        interaction.guild.id = 99
        interaction.guild.owner_id = 123
        interaction.user.guild_permissions = MagicMock(
            manage_guild=False, manage_channels=False, administrator=False)
        interaction.user.roles = []
        return interaction

    async def test_all_extensions_register_without_content_policing(self):
        import bot

        async with bot.Zafven() as client:
            for extension in bot.INITIAL_COGS:
                await client.load_extension(extension)
            commands = {command.qualified_name for command in client.tree.walk_commands()}
            expected = {
                "ask", "audit", "forge", "play", "playlist share", "defaultmusic add",
                "vc join", "say", "vibe", "rank", "capsule", "cipher", "solve",
                "mood", "invite", "report", "kick_inactive", "memory", "teach",
            }
            self.assertTrue(expected <= commands, expected - commands)
            self.assertNotIn("strikes check", commands)
            self.assertNotIn("profile", commands)
            # No installed message listener may delete or timeout a posted message.
            import inspect
            for listener in client.extra_events.get("on_message", []):
                source = inspect.getsource(listener)
                self.assertNotIn("message.delete(", source)
                self.assertNotIn(".timeout(", source)
            print(f"Registered {len(client.extensions)} extensions / {len(commands)} commands and groups")

    async def test_forge_returns_code_without_button(self):
        from cogs.forge_cog import ForgeCog

        bot = MagicMock()
        bot.gateway.narrate = AsyncMock(return_value="Design\n```python\nprint('hello')\n```")
        interaction = self.interaction()
        cog = ForgeCog(bot)
        await ForgeCog.forge.callback(cog, interaction, "Build a hello world CLI", "Python")
        bot.gateway.narrate.assert_awaited_once()
        kwargs = interaction.followup.send.call_args.kwargs
        self.assertNotIn("view", kwargs)
        self.assertIn(b"print('hello')", kwargs["file"].fp.read())

    async def test_audit_returns_report_and_fix_without_button(self):
        from cogs.audit_cog import AuditCog

        bot = MagicMock()
        bot.gateway.narrate = AsyncMock(return_value="Finding and proposed corrected code")
        attachment = MagicMock(filename="example.py", size=20)
        attachment.read = AsyncMock(return_value=b"print('hello')")
        interaction = self.interaction()
        await AuditCog.audit.callback(AuditCog(bot), interaction, attachment)
        bot.gateway.narrate.assert_awaited_once()
        self.assertIn("proposed corrected files", bot.gateway.narrate.call_args.args[1])
        kwargs = interaction.followup.send.call_args.kwargs
        self.assertNotIn("view", kwargs)
        self.assertIn(b"proposed corrected code", kwargs["file"].fp.read())

    async def test_code_generation_failure_returns_error(self):
        from cogs.forge_cog import ForgeCog
        from core.model_gateway import GatewayError

        bot = MagicMock()
        bot.gateway.narrate = AsyncMock(side_effect=GatewayError("offline"))
        interaction = self.interaction()
        await ForgeCog.forge.callback(ForgeCog(bot), interaction, "Build a hello world CLI")
        self.assertNotIn("file", interaction.followup.send.call_args.kwargs)
        self.assertIn("unreachable", interaction.followup.send.call_args.args[0])

    async def test_audit_still_bounds_uploads(self):
        from cogs.audit_cog import AuditCog, MAX_UPLOAD_BYTES

        bot = MagicMock()
        bot.gateway.narrate = AsyncMock()
        attachment = MagicMock(size=MAX_UPLOAD_BYTES + 1)
        attachment.read = AsyncMock()
        interaction = self.interaction()
        await AuditCog.audit.callback(AuditCog(bot), interaction, attachment)
        attachment.read.assert_not_awaited()
        bot.gateway.narrate.assert_not_awaited()

    async def test_nonowner_can_edit_default_playlist(self):
        from cogs.music_cog import MusicCog

        cog = MusicCog(MagicMock())
        cog._load_default_queries = AsyncMock(return_value=[])
        cog._save_default_queries = AsyncMock()
        interaction = self.interaction()
        await MusicCog.default_add.callback(cog, interaction, "a song")
        cog._save_default_queries.assert_awaited_once_with(interaction.guild, ["a song"])

    async def test_music_controls_do_not_require_dj_permissions(self):
        from cogs.music_cog import MusicCog
        from discord import app_commands

        cog = MusicCog(MagicMock())
        interaction = self.interaction()
        await MusicCog.loop.callback(cog, interaction, app_commands.Choice(name="track", value="track"))
        self.assertEqual(cog._state(interaction.guild.id).loop_mode, "track")

    async def test_bot_created_personal_invite_credits_human_owner(self):
        from cogs.invites_cog import InvitesCog

        cog = InvitesCog(MagicMock())
        guild = MagicMock(id=99)
        member = MagicMock(id=7)
        owner = MagicMock(id=8, bot=False)
        guild.get_member.return_value = owner
        invite = MagicMock(code="personal", uses=1)
        invite.inviter.bot = True
        cog._safe_invites = AsyncMock(return_value=[invite])
        with patch("cogs.invites_cog.invites.owner_of_code", AsyncMock(return_value=8)):
            self.assertIs(await cog._attribute(guild, member), owner)

    async def test_personal_invite_does_not_credit_self(self):
        from cogs.invites_cog import InvitesCog

        cog = InvitesCog(MagicMock())
        guild = MagicMock(id=99)
        member = MagicMock(id=7, bot=False)
        guild.get_member.return_value = member
        cog._safe_invites = AsyncMock(return_value=[MagicMock(code="self", uses=1)])
        with patch("cogs.invites_cog.invites.owner_of_code", AsyncMock(return_value=7)):
            self.assertIsNone(await cog._attribute(guild, member))

    async def test_answer_style_flag_is_honored_at_gateway(self):
        from core.model_gateway import ModelGateway

        gateway = ModelGateway()
        gateway._session = MagicMock(closed=False)
        gateway._post_with_retry = AsyncMock(return_value="answer")
        with patch("config.UNCENSORED_MODE", False):
            await gateway.narrate(persona_system_prompt("profile"), "question", web_search=False)
        payload = gateway._post_with_retry.call_args.args[0]
        self.assertNotIn("[UNCENSORED ACTIVE]", payload["messages"][0]["content"])
        with patch("config.UNCENSORED_MODE", True):
            await gateway.narrate(persona_system_prompt("profile"), "question", web_search=False)
        payload = gateway._post_with_retry.call_args.args[0]
        self.assertEqual(payload["messages"][0]["content"].count("[UNCENSORED ACTIVE]"), 1)


class AvaSportsTests(unittest.TestCase):
    """Ava sports-betting: cross-book read of one game (no network)."""

    HOME, AWAY = "Kansas City Chiefs", "Denver Broncos"

    @staticmethod
    def _dec(a: int) -> float:
        return 1 + a / 100 if a > 0 else 1 + 100 / abs(a)

    def _book(self, key, ml_home, ml_away, spread=-10.5, sp_juice=-110, total=44.5, over=-110, under=-110):
        d = self._dec
        return {"key": key, "title": key, "markets": [
            {"key": "h2h", "outcomes": [{"name": self.HOME, "price": d(ml_home)},
                                        {"name": self.AWAY, "price": d(ml_away)}]},
            {"key": "spreads", "outcomes": [{"name": self.HOME, "price": d(sp_juice), "point": spread},
                                            {"name": self.AWAY, "price": d(-110), "point": -spread}]},
            {"key": "totals", "outcomes": [{"name": "Over", "price": d(over), "point": total},
                                           {"name": "Under", "price": d(under), "point": total}]}]}

    def _event(self, books, sport="americanfootball_nfl"):
        from datetime import datetime, timedelta, timezone
        start = (datetime.now(timezone.utc) + timedelta(hours=20)).isoformat().replace("+00:00", "Z")
        return {"id": "g1", "sport_key": sport, "sport_title": "NFL", "commence_time": start,
                "home_team": self.HOME, "away_team": self.AWAY, "bookmakers": books}

    def test_needs_two_books(self) -> None:
        from core import ava
        self.assertIsNone(ava.analyze(self._event([self._book("draftkings", -200, 170)])))

    def test_sharp_books_stronger_than_retail_is_reported(self) -> None:
        from core import ava
        ev = self._event([self._book("draftkings", -370, 300), self._book("fanduel", -375, 300),
                          self._book("betmgm", -370, 295), self._book("pinnacle", -430, 360),
                          self._book("lowvig", -425, 355)])
        r = ava.analyze(ev)
        self.assertEqual(r.winner, self.HOME)
        self.assertTrue(any("sharper ML" in i for i in r.ml_insights))
        self.assertTrue(any("sharp books price the winner stronger" in c for c in r.confidence_reasons))
        self.assertTrue(1 <= r.confidence <= 99)

    def test_spread_ml_discrepancy_gives_cover_angle(self) -> None:
        from core import ava
        # -14 in the NFL implies ~85% to win, but the ML only says ~67%
        books = [self._book(k, -200, 170, spread=-14) for k in ("draftkings", "fanduel", "betmgm", "pinnacle")]
        r = ava.analyze(self._event(books))
        self.assertIn("covers", r.sharp_angle)
        self.assertIn(self.AWAY, r.sharp_angle)

    def test_movement_measured_from_baseline(self) -> None:
        from core import ava
        before = self._event([self._book(k, -300, 250) for k in ("draftkings", "fanduel", "pinnacle")])
        baseline = ava.snapshot(before)
        after = self._event([self._book(k, -400, 320) for k in ("draftkings", "fanduel", "pinnacle")])
        r = ava.analyze(after, baseline)
        self.assertTrue(any("confidence rising" in i for i in r.ml_insights))
        # merge keeps the first observation
        later = ava.merge_baseline(baseline, ava.snapshot(after))
        self.assertEqual(later["ml"], baseline["ml"])

    def test_total_juice_skew_and_unconnected_data_are_honest(self) -> None:
        from core import ava
        books = [self._book(k, -150, 130, over=-125, under=105) for k in ("draftkings", "fanduel", "pinnacle")]
        r = ava.analyze(self._event(books))
        self.assertTrue(any("shading the over" in i for i in r.total_insights))
        self.assertTrue(any("not computed" in n for n in r.not_connected))

    def test_embed_fits_discord_limits(self) -> None:
        from core import ava
        from cogs.sports_cog import _embed
        books = [self._book(f"book{i}", -150 - i, 130 + i) for i in range(14)]
        e = _embed(ava.analyze(self._event(books)))
        self.assertLessEqual(len(e), 6000)
        self.assertIn("…and", e.description)

    def test_find_event_by_team(self) -> None:
        from core import sportspick
        ev = self._event([])
        self.assertIs(sportspick.find_event([ev], "broncos"), ev)
        self.assertIsNone(sportspick.find_event([ev], "lakers"))


class AvaScheduleTests(unittest.IsolatedAsyncioTestCase):
    """12:00 PM Eastern schedule, DST-aware; sport of the day from today's slate."""

    def test_noon_eastern_in_winter_and_summer(self) -> None:
        import datetime as dt
        from zoneinfo import ZoneInfo
        from cogs.sports_cog import is_post_window
        et = ZoneInfo("America/New_York")
        self.assertFalse(is_post_window(dt.datetime(2026, 12, 1, 11, 59, tzinfo=et)))
        self.assertTrue(is_post_window(dt.datetime(2026, 12, 1, 12, 0, tzinfo=et)))   # EST = 17:00 UTC
        self.assertTrue(is_post_window(dt.datetime(2026, 7, 1, 12, 5, tzinfo=et)))    # EDT = 16:05 UTC
        self.assertFalse(is_post_window(dt.datetime(2026, 7, 1, 21, 0, tzinfo=et)))   # too late to post
        noon_winter = dt.datetime(2026, 12, 1, 12, 0, tzinfo=et).astimezone(dt.timezone.utc)
        noon_summer = dt.datetime(2026, 7, 1, 12, 0, tzinfo=et).astimezone(dt.timezone.utc)
        self.assertEqual((noon_winter.hour, noon_summer.hour), (17, 16))

    def test_today_filter_prefers_todays_games(self) -> None:
        import datetime as dt
        from core import sportspick
        now = dt.datetime(2026, 12, 1, 17, 0, tzinfo=dt.timezone.utc)

        def event(eid, sport, hours, home_odds):
            start = (now + dt.timedelta(hours=hours)).isoformat().replace("+00:00", "Z")
            books = [{"key": f"b{i}", "title": f"B{i}", "markets": [{"key": "h2h", "outcomes": [
                {"name": "H", "price": home_odds}, {"name": "A", "price": 2.0}]}]} for i in range(5)]
            return {"id": eid, "sport_key": sport, "sport_title": sport, "commence_time": start,
                    "home_team": "H", "away_team": "A", "bookmakers": books}

        today = event("nba1", "basketball_nba", 3, 1.9)
        tomorrow = event("nfl1", "americanfootball_nfl", 30, 1.9)
        until = now + dt.timedelta(hours=12)
        pick = sportspick.choose([tomorrow, today], now, until=until)
        self.assertEqual((pick.event_id, pick.sport_key), ("nba1", "basketball_nba"))
        self.assertIsNone(sportspick.choose([tomorrow], now, until=until))

    async def test_only_in_season_sports_are_scanned(self) -> None:
        from core import sportspick

        class Resp:
            status = 200
            async def json(self):
                return [{"key": "basketball_nba", "active": True},
                        {"key": "baseball_mlb", "active": False}]
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False

        session = MagicMock()
        session.get = MagicMock(return_value=Resp())
        got = await sportspick.active_sports(session, "k", ["basketball_nba", "baseball_mlb"])
        self.assertEqual(got, ["basketball_nba"])


class ClearEverythingTests(unittest.IsolatedAsyncioTestCase):
    def _interaction(self, user_id):
        i = MagicMock()
        i.user.id = user_id
        i.response.send_message = AsyncMock()
        i.response.edit_message = AsyncMock()
        i.edit_original_response = AsyncMock()
        i.guild.me.guild_permissions.manage_channels = True
        return i

    def _channel(self, name="general", category=None):
        ch = MagicMock(spec=discord.TextChannel)
        ch.name, ch.category, ch.position, ch.mention = name, category, 4, f"#{name}"
        fresh = MagicMock(mention=f"#{name}")
        fresh.edit = AsyncMock()
        ch.clone = AsyncMock(return_value=fresh)
        ch.delete = AsyncMock()
        return ch, fresh

    async def test_everything_asks_first_then_recreates_channel(self) -> None:
        import config as cfg
        from cogs.owner_cog import OwnerCog, _WipeConfirm
        cog = OwnerCog(MagicMock())
        ch, fresh = self._channel()
        i = self._interaction(cfg.OWNER_ID)
        await OwnerCog.clear.callback(cog, i, channel=ch, everything=True)
        view = i.response.send_message.call_args.kwargs["view"]
        self.assertIsInstance(view, _WipeConfirm)
        ch.delete.assert_not_awaited()                       # nothing happens before confirming
        await view.confirm.callback(self._interaction(cfg.OWNER_ID))
        ch.clone.assert_awaited_once()
        fresh.edit.assert_awaited_once_with(position=4)
        ch.delete.assert_awaited_once()

    async def test_cancel_and_non_owner_do_nothing(self) -> None:
        import config as cfg
        from cogs.owner_cog import OwnerCog, _WipeConfirm
        ch, _ = self._channel()
        view = _WipeConfirm(cfg.OWNER_ID, ch)
        self.assertFalse(await view.interaction_check(self._interaction(cfg.OWNER_ID + 1)))
        await view.cancel.callback(self._interaction(cfg.OWNER_ID))
        ch.clone.assert_not_awaited()
        cog = OwnerCog(MagicMock())
        stranger = self._interaction(cfg.OWNER_ID + 1)
        await OwnerCog.clear.callback(cog, stranger, channel=ch, everything=True)
        self.assertIn("owner only", stranger.response.send_message.call_args.args[0])

    async def test_internal_channels_cannot_be_wiped(self) -> None:
        import config as cfg
        from cogs.owner_cog import OwnerCog
        cog = OwnerCog(MagicMock())
        for ch, _ in (self._channel(cfg.DATA_CHANNEL),
                      self._channel("asher-notes", MagicMock(name="cat"))):
            if ch.category is not None:
                ch.category.name = cfg.USER_MEMORY_CATEGORY
            i = self._interaction(cfg.OWNER_ID)
            await OwnerCog.clear.callback(cog, i, channel=ch, everything=True)
            self.assertNotIn("view", i.response.send_message.call_args.kwargs)
            ch.clone.assert_not_awaited()


class AvaMindTests(unittest.IsolatedAsyncioTestCase):
    """Ava without an odds key: ESPN's real slate + Mistral (aureon) making the call."""

    @staticmethod
    def _espn_event(eid, home, away, hours=5, layout="current", state="pre"):
        from datetime import datetime, timedelta, timezone
        start = (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%MZ")
        comp = {"competitors": [
            {"homeAway": "home", "team": {"displayName": home, "abbreviation": home[:3].upper()},
             "records": [{"name": "overall", "type": "total", "summary": "12-4"},
                         {"name": "Home", "type": "home", "summary": "7-1"}]},
            {"homeAway": "away", "team": {"displayName": away, "abbreviation": away[:3].upper()},
             "records": [{"name": "overall", "type": "total", "summary": "8-8"},
                         {"name": "Road", "type": "road", "summary": "3-5"}]}],
            "venue": {"fullName": "Arena", "indoor": True}}
        if layout == "current":
            comp["odds"] = [{"provider": {"name": "ESPN BET"}, "details": "HOM -4.5",
                             "moneyline": {"home": {"open": {"odds": "-160"}, "close": {"odds": "-185"}},
                                           "away": {"open": {"odds": "+135"}, "close": {"odds": "+155"}}},
                             "pointSpread": {"home": {"open": {"line": "-3.5"}, "close": {"line": "-4.5"}},
                                             "away": {"open": {"line": "+3.5"}, "close": {"line": "+4.5"}}},
                             "total": {"over": {"open": {"line": "o221.5"}, "close": {"line": "o224.5"}}}}]
        elif layout == "legacy":
            comp["odds"] = [{"provider": {"name": "ESPN BET"}, "details": "HOM -4.5", "spread": -4.5,
                             "overUnder": 224.5, "homeTeamOdds": {"moneyLine": -185},
                             "awayTeamOdds": {"moneyLine": 155}}]
        return {"id": eid, "date": start, "status": {"type": {"state": state}}, "competitions": [comp]}

    def test_parses_current_layout_with_opening_lines(self) -> None:
        from core import espn
        g = espn.parse_event(self._espn_event("1", "Home Hawks", "Away Owls"), "nba", "NBA")
        self.assertEqual((g.home.ml_open, g.home.ml_now, g.away.ml_now), (-160, -185, 155))
        self.assertEqual((g.home.spread_open, g.home.spread_now), (-3.5, -4.5))
        self.assertEqual((g.total_open, g.total_now), (221.5, 224.5))
        self.assertEqual((g.home.record, g.home.split, g.away.split), ("12-4", "7-1", "3-5"))
        text = espn.describe(g)
        self.assertIn("-160 (open) → -185 (now)", text)
        self.assertIn("single book", text)

    def test_parses_legacy_layout_and_skips_started_games(self) -> None:
        from core import espn
        g = espn.parse_event(self._espn_event("2", "Home Hawks", "Away Owls", layout="legacy"), "nba", "NBA")
        self.assertEqual((g.home.ml_now, g.away.ml_now, g.home.spread_now, g.total_now), (-185, 155, -4.5, 224.5))
        self.assertIsNone(espn.parse_event(self._espn_event("3", "A", "B", state="in"), "nba", "NBA"))
        bare = espn.parse_event(self._espn_event("4", "A", "B", layout="none"), "nba", "NBA")
        self.assertFalse(bare.has_odds)

    def _games(self):
        from core import espn
        return [espn.parse_event(self._espn_event(str(i), f"Home{i}", f"Away{i}", hours=3 + i), lg, lg.upper())
                for i, lg in enumerate(["nba", "nba", "nba", "nhl", "ncaab"])]

    def test_slate_interleaves_leagues(self) -> None:
        from core import ava_mind
        slate = ava_mind.build_slate(self._games())
        self.assertEqual([g.league for g in slate[:3]], ["nba", "nhl", "ncaab"])

    async def test_mistral_read_is_validated_against_real_data(self) -> None:
        from core import ava_mind
        games = self._games()
        good = json.dumps({"game_id": "3", "sport_reason": "cleanest read on the board",
                           "winner": "Home3", "confidence": 71, "confidence_reason": "home split + line moving",
                           "aureon_win_prob": 66, "projected_total": 226,
                           "moneyline_insight": "favorite shortened — likely sharp money",
                           "spread_insight": "-3.5 to -4.5", "total_insight": "up 3",
                           "sharp_angle": "Home3 ML before it moves again"})
        gateway = MagicMock()
        gateway.narrate = AsyncMock(side_effect=["here's my read: {\"game_id\": \"999\"}", good])
        read = await ava_mind.read_slate(gateway, games)
        self.assertEqual(gateway.narrate.await_count, 2)          # first (invented game) rejected
        self.assertEqual((read.game.id, read.winner, read.confidence, read.aureon_prob), ("3", "Home3", 71, 66))
        self.assertAlmostEqual(read.market_prob, 0.6234, places=3)  # computed from -185/+155, not the model
        system = gateway.narrate.call_args.args[0]
        self.assertIn("aureon", system.lower())
        self.assertIn("never invent odds", system)

    async def test_bad_reads_fail_honestly(self) -> None:
        from core import ava_mind
        from core.model_gateway import GatewayError
        gateway = MagicMock()
        gateway.narrate = AsyncMock(return_value=json.dumps(
            {"game_id": "0", "winner": "Somebody Else", "confidence": 80}))
        with self.assertRaises(GatewayError):
            await ava_mind.read_slate(gateway, self._games())

    async def test_cog_posts_real_lines_with_avas_read(self) -> None:
        from core import ava_mind
        from cogs import sports_cog
        games = self._games()
        read = ava_mind.validate({"game_id": "0", "winner": "Home0", "confidence": 64,
                                  "confidence_reason": "r", "aureon_win_prob": 60,
                                  "sharp_angle": "angle"}, games)
        bot = MagicMock()
        cog = sports_cog.SportsCog.__new__(sports_cog.SportsCog)
        cog.bot = bot
        with patch("cogs.sports_cog.espn.fetch_slate", AsyncMock(return_value=games)), \
             patch("cogs.sports_cog.ava_mind.read_slate", AsyncMock(return_value=read)), \
             patch("config.ODDS_API_KEY", ""):
            embed, why = await cog._make_read()
        self.assertEqual(why, "")
        text = embed.description + " ".join(f.value for f in embed.fields)
        self.assertIn("-160 → -185", text)                      # real ESPN line movement
        self.assertIn("aureon's derived win probability: **60%**", text)
        self.assertIn("ESPN", embed.footer.text)

    def test_needs_mistral_without_an_odds_key(self) -> None:
        from cogs.sports_cog import SportsCog
        with patch("config.ODDS_API_KEY", ""), patch("config.MISTRAL_API_KEY", ""):
            self.assertIn("MISTRAL_API_KEY", SportsCog.available())
        with patch("config.ODDS_API_KEY", ""), patch("config.MISTRAL_API_KEY", "set"):
            self.assertEqual(SportsCog.available(), "")


class GatewayErrorHandlingTests(unittest.IsolatedAsyncioTestCase):
    """Mistral account problems fail fast and clearly; plan-blocked models fall back."""

    class _Resp:
        def __init__(self, status, body="", data=None):
            self.status, self._body, self._data = status, body, data
        async def text(self):
            return self._body
        async def json(self):
            return self._data
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False

    def _gateway(self, responses):
        from core.model_gateway import ModelGateway
        gw = ModelGateway(api_key="test-key")
        gw._session = MagicMock(closed=False)
        gw._session.post = MagicMock(side_effect=responses)
        return gw

    async def test_no_plan_fails_once_with_a_clear_message(self) -> None:
        from core.model_gateway import GatewayError
        gw = self._gateway([self._Resp(402, '{"type":"billing_no_api_budget_configured"}')])
        with self.assertRaises(GatewayError) as ctx:
            await gw._post_with_retry({"model": "mistral-small-latest", "messages": []})
        self.assertIn("no API plan", str(ctx.exception))
        self.assertEqual(gw._session.post.call_count, 1)        # no pointless retries

    async def test_plan_blocked_model_falls_back_to_chat_model(self) -> None:
        from core import model_gateway
        model_gateway._UNAVAILABLE_MODELS.clear()
        ok = {"choices": [{"message": {"content": "hi"}}]}
        gw = self._gateway([self._Resp(403, '{"type":"tier_not_allowed"}'), self._Resp(200, data=ok)])
        with patch("config.CHAT_MODEL", "mistral-small-latest"):
            out = await gw._post_with_retry({"model": "mistral-large-latest", "messages": []})
        self.assertEqual(out, "hi")
        second = gw._session.post.call_args_list[1].kwargs["json"]["model"]
        self.assertEqual(second, "mistral-small-latest")
        self.assertIn("mistral-large-latest", model_gateway._UNAVAILABLE_MODELS)
        model_gateway._UNAVAILABLE_MODELS.clear()


class ChatOfflineNoticeTests(unittest.IsolatedAsyncioTestCase):
    async def test_mention_while_brain_offline_explains_once(self) -> None:
        from contextlib import asynccontextmanager
        from cogs.chat_cog import ChatCog
        from core.model_gateway import GatewayError
        from core.user_memory import empty_state
        bot = MagicMock()
        bot.user.id = 1
        bot.gateway.narrate = AsyncMock(side_effect=GatewayError(
            "the brain is offline: the Mistral account has no API plan yet"))
        bot.get_cog.return_value = None
        bot.intelligence = None
        cog = ChatCog(bot)
        cog._context = AsyncMock(return_value="hi zafven")

        def mention():
            m = MagicMock()
            m.content = "<@1> hey"
            m.author.bot, m.author.id, m.author.display_name = False, 2, "User"
            m.guild.id, m.channel.id, m.channel.name = 10, 20, "general"
            m.channel.category = m.channel.parent = None
            m.channel.permissions_for.return_value.send_messages = True
            m.mentions = [bot.user]
            m.reference = None
            m.attachments = []
            m.add_reaction = AsyncMock()
            m.reply = AsyncMock()

            @asynccontextmanager
            async def typing():
                yield
            m.channel.typing = typing
            return m

        first, second = mention(), mention()
        with patch("cogs.chat_cog.chat_memory.get_notes", AsyncMock(return_value=[])), \
             patch("cogs.chat_cog.user_memory.load", AsyncMock(return_value=empty_state())), \
             patch("cogs.chat_cog.persona.get_directive", AsyncMock(return_value="")), \
             patch("cogs.chat_cog.culture.get_digest", AsyncMock(return_value="")), \
             patch("cogs.chat_cog.custombrain.get_text", AsyncMock(return_value="")), \
             patch("cogs.chat_cog.learned.relevant", AsyncMock(return_value=[])):
            await cog.on_message(first)
            cog._user_cooldown.clear()
            await cog.on_message(second)
        first.add_reaction.assert_awaited_with("💤")
        first.reply.assert_awaited_once()
        self.assertIn("brain is offline", first.reply.call_args.args[0])
        second.reply.assert_not_awaited()            # once per channel per 10 minutes


class QuoteThemeTests(unittest.IsolatedAsyncioTestCase):
    def test_avatar_is_a_borderless_rounded_square(self) -> None:
        import io as _io
        from PIL import Image
        from core import quoteimg
        buf = _io.BytesIO()
        Image.new("RGB", (64, 64), (200, 30, 30)).save(buf, "PNG")
        tile = quoteimg._avatar_tile(buf.getvalue(), 100)
        self.assertEqual(tile.getpixel((0, 0))[3], 0)            # rounded corner is transparent
        self.assertEqual(tile.getpixel((50, 0))[:3], (200, 30, 30))  # straight top edge, no ring
        self.assertEqual(tile.getpixel((0, 50))[:3], (200, 30, 30))  # straight side, no ring

    async def test_named_theme_is_used(self) -> None:
        from cogs import quote_cog
        names = {c.name: c.value for c in quote_cog.THEME_CHOICES}
        self.assertEqual(names["golden hour"], "gold")
        self.assertEqual(names["emerald veil"], "emerald")
        self.assertEqual(names["amber haze"], "amber")
        self.assertIn("surprise me (random)", names)
        user = MagicMock(display_name="Asher", name="asher")
        user.display_avatar.replace.return_value.read = AsyncMock(return_value=None)
        with patch("cogs.quote_cog.quoteimg.render_quote", return_value=b"png") as render:
            await quote_cog._render(user, "words", 1, theme="emerald")
            self.assertEqual(render.call_args.args[5], "emerald")
            await quote_cog._render(user, "words", 1, theme="random")
            self.assertIsNone(render.call_args.args[5])           # random → seeded pick


class QuotePressTests(unittest.IsolatedAsyncioTestCase):
    """The quote press: bounded queue, honest overflow, timeout, cache (threads here)."""

    def setUp(self) -> None:
        from core import quote_press
        quote_press.reset()
        self.qp = quote_press

    def tearDown(self) -> None:
        self.qp.reset()

    async def test_concurrent_requests_all_finish_and_repeats_are_cached(self) -> None:
        import time as _t
        calls = []

        def fake(*args):
            calls.append(args); _t.sleep(0.01); return b"\x89PNG" + repr(args[1]).encode()
        with patch("config.QUOTE_WORKERS", 0), patch("core.quote_press.quoteimg.render_quote", fake):
            press = self.qp.press()
            out = await asyncio.gather(*[press.render(None, f"q{i}", "n") for i in range(40)])
            self.assertEqual(len(out), 40)
            self.assertTrue(all(o.startswith(b"\x89PNG") for o in out))
            again = await press.render(None, "q39", "n")
            self.assertEqual(again, out[39])
            self.assertEqual(len(calls), 40)                 # repeat came from the cache

    async def test_overflow_gets_an_honest_busy_reply(self) -> None:
        import time as _t
        from core.quote_images import QuoteImageError

        def slow(*args):
            _t.sleep(0.05); return b"png"
        with patch("config.QUOTE_WORKERS", 0), patch("config.QUOTE_MAX_QUEUE", 5), \
                patch("core.quote_press.quoteimg.render_quote", slow):
            press = self.qp.press()
            res = await asyncio.gather(*[press.render(None, f"x{i}", "n") for i in range(12)],
                                       return_exceptions=True)
        busy = [r for r in res if isinstance(r, QuoteImageError)]
        self.assertEqual(sum(isinstance(r, bytes) for r in res), 5)
        self.assertEqual(len(busy), 7)
        self.assertIn("try again in a minute", str(busy[0]))

    async def test_stuck_render_times_out_cleanly(self) -> None:
        import time as _t
        from core.quote_images import QuoteImageError

        def stuck(*args):
            _t.sleep(1.5); return b"png"
        with patch("config.QUOTE_WORKERS", 0), patch("config.QUOTE_TIMEOUT", 0.2), \
                patch("core.quote_press.quoteimg.render_quote", stuck):
            with self.assertRaises(QuoteImageError):
                await self.qp.press().render(None, "slow", "n")
        self.assertEqual(self.qp.press().waiting, 0)            # queue slot released

    def test_auto_workers_follow_the_container_cpu_budget(self) -> None:
        with patch("config.QUOTE_WORKERS", -1), patch("core.quote_press.cpu_budget", return_value=64):
            self.assertEqual(self.qp.QuotePress().workers, 4)  # capped on huge hosts
        with patch("config.QUOTE_WORKERS", -1), patch("core.quote_press.cpu_budget", return_value=2):
            self.assertEqual(self.qp.QuotePress().workers, 2)
        with patch("config.QUOTE_WORKERS", 0):
            self.assertEqual(self.qp.QuotePress().workers, 0)


class RerunQuoteTests(unittest.IsolatedAsyncioTestCase):
    """/rerunquote: retryable failures are saved per user and redrawn on demand."""

    def setUp(self) -> None:
        from cogs import quote_cog
        self.qc = quote_cog
        self.store = MagicMock()
        self.store.get = MagicMock(return_value={})
        self.store.set = AsyncMock()
        self.patches = [patch("cogs.quote_cog.store_mod.get_store", AsyncMock(return_value=self.store)),
                        patch("cogs.quote_cog._SAVE_DELAY", 0.01)]
        for p in self.patches:
            p.start()
        self.bot = MagicMock()
        self.bot.gateway.narrate = AsyncMock(return_value="small steps still move you forward.")
        self.cog = quote_cog.QuoteCog(self.bot)
        self.guild = MagicMock(id=10)
        self.bot.get_guild.return_value = self.guild

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()

    def _interaction(self, uid=7, iid=1001):
        i = MagicMock()
        i.id, i.guild = iid, self.guild
        i.user.id, i.user.display_name, i.user.name = uid, "Asher", "asher"
        i.user.display_avatar.replace.return_value.read = AsyncMock(return_value=None)
        i.response.defer = AsyncMock()
        i.followup.send = AsyncMock()
        return i

    async def test_busy_failure_is_saved_but_user_mistakes_are_not(self) -> None:
        from core.quote_press import QuoteBusyError
        i = self._interaction()
        with patch("cogs.quote_cog._render", AsyncMock(side_effect=QuoteBusyError("press is slammed"))):
            await self.qc.QuoteCog.quote.callback(self.cog, i, text="keep moving.")
        self.assertIn("/rerunquote", i.followup.send.call_args.args[0])
        jobs = await self.cog._jobs(self.guild)
        self.assertEqual(jobs["7"][0]["text"], "keep moving.")
        i2 = self._interaction(iid=1002)
        await self.qc.QuoteCog.quote.callback(self.cog, i2, text="x" * 800)     # too long = user's fix
        self.assertEqual(len(jobs["7"]), 1)
        self.assertNotIn("/rerunquote", i2.followup.send.call_args.args[0])

    async def test_rerun_redraws_only_your_quotes_and_clears_them(self) -> None:
        jobs = await self.cog._jobs(self.guild)
        jobs["7"] = [{"id": "11", "user": 7, "kind": "text", "text": "one", "theme": "gold", "ts": int(time.time())},
                     {"id": "12", "user": 7, "kind": "text", "text": "two", "theme": None, "ts": int(time.time())}]
        jobs["8"] = [{"id": "13", "user": 8, "kind": "text", "text": "theirs", "ts": int(time.time())}]
        i = self._interaction(uid=7)
        with patch("cogs.quote_cog._render", AsyncMock(return_value=b"png")) as render:
            await self.qc.QuoteCog.rerunquote.callback(self.cog, i)
        self.assertEqual([c.args[1] for c in render.call_args_list], ["one", "two"])
        self.assertEqual(render.call_args_list[0].kwargs["theme"], "gold")       # same card as asked
        files = [c for c in i.followup.send.call_args_list if "file" in c.kwargs]
        self.assertEqual(len(files), 2)
        self.assertNotIn("7", jobs)
        self.assertIn("8", jobs)                                                 # not yours, untouched
        self.assertIn("2", i.followup.send.call_args.args[0])

    async def test_still_failing_jobs_stay_saved(self) -> None:
        from core.quote_press import QuoteBusyError
        jobs = await self.cog._jobs(self.guild)
        jobs["7"] = [{"id": "11", "user": 7, "kind": "text", "text": "one", "ts": int(time.time())}]
        i = self._interaction()
        with patch("cogs.quote_cog._render", AsyncMock(side_effect=QuoteBusyError("still busy"))):
            await self.qc.QuoteCog.rerunquote.callback(self.cog, i)
        self.assertEqual(len(jobs["7"]), 1)
        self.assertIn("still failing", i.followup.send.call_args.args[0])

    async def test_inspired_rerun_reuses_the_ai_line(self) -> None:
        from core.quote_press import QuoteBusyError
        i = self._interaction()
        img = MagicMock(content_type="image/png", size=100, url="https://cdn.example/x.png")
        img.read = AsyncMock(return_value=b"img")
        with patch("cogs.quote_cog.vision_image", return_value=b"jpg"), \
             patch("cogs.quote_cog._render", AsyncMock(side_effect=QuoteBusyError("busy"))):
            await self.qc.QuoteCog.quote.callback(self.cog, i, image=img)
        jobs = await self.cog._jobs(self.guild)
        self.assertEqual(jobs["7"][0]["text"], "small steps still move you forward.")
        with patch("cogs.quote_cog._render", AsyncMock(return_value=b"png")) as render:
            await self.qc.QuoteCog.rerunquote.callback(self.cog, self._interaction(iid=2000))
        self.assertEqual(self.bot.gateway.narrate.await_count, 1)               # not re-generated
        self.assertEqual(render.call_args.kwargs["footer"], self.qc._AI_FOOTER)

    async def test_restart_mid_render_saves_the_quote(self) -> None:
        self.cog._inflight["55"] = (10, {"id": "55", "user": 7, "kind": "text", "text": "half drawn"})
        await self.cog.on_shutdown()
        jobs = await self.cog._jobs(self.guild)
        self.assertEqual(jobs["7"][0]["reason"], "the bot restarted while drawing it")
        self.store.set.assert_awaited()

    async def test_failure_burst_is_one_store_write(self) -> None:
        for n in range(30):
            await self.cog._record_failure(self.guild, {"id": str(n), "user": n % 3, "kind": "text", "text": "t"},
                                           "busy")
        await asyncio.sleep(0.05)
        self.assertEqual(self.store.set.await_count, 1)
        saved = self.store.set.call_args.args[1]
        self.assertTrue(all(len(v) <= 10 for v in saved.values()))              # capped per user


class AuditFixTests(unittest.IsolatedAsyncioTestCase):
    """Regression tests for the bugs found in the full audit."""

    async def test_one_person_cannot_flood_the_quote_queue(self) -> None:
        from cogs import quote_cog
        cog = quote_cog.QuoteCog(MagicMock())
        for n in range(quote_cog._MAX_INFLIGHT_PER_USER):
            cog._inflight[str(n)] = (10, {"id": str(n), "user": 7})
        i = MagicMock()
        i.id, i.guild = 99, MagicMock(id=10)
        i.user.id = 7
        i.response.defer = AsyncMock()
        i.followup.send = AsyncMock()
        with patch("cogs.quote_cog._render", AsyncMock(return_value=b"png")) as render:
            await quote_cog.QuoteCog.quote.callback(cog, i, text="one more")
        render.assert_not_awaited()
        self.assertIn("already have", i.followup.send.call_args.args[0])

    def test_feed_with_a_doctype_is_refused(self) -> None:
        from core import social_import as si
        bomb = '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]><rss><channel/></rss>'
        with self.assertRaises(si.ImportError_):
            si.parse_feed(bomb, si.Source("rss", "x", "x"), 5)



    # ── security ──
    async def test_bot_never_pings_everyone_or_roles_by_default(self) -> None:
        import bot
        async with bot.Zafven() as client:
            am = client.allowed_mentions
            self.assertFalse(am.everyone)
            self.assertFalse(am.roles)
            # a feature that must ping mods can still opt in per message
            merged = am.merge(discord.AllowedMentions(roles=[discord.Object(id=5)]))
            self.assertTrue(merged.roles)
            self.assertFalse(merged.everyone)

    async def test_command_errors_do_not_leak_internals(self) -> None:
        import bot
        i = MagicMock()
        i.response.is_done.return_value = False
        i.response.send_message = AsyncMock()
        err = discord.app_commands.CommandInvokeError(MagicMock(), KeyError("/opt/secret/path token=abc"))
        with patch.object(bot.log, "exception"):
            await bot.Zafven.on_app_command_error(MagicMock(_respond=bot.Zafven._respond), i, err)
        text = i.response.send_message.call_args.args[0]
        self.assertIn("KeyError", text)
        self.assertNotIn("secret", text)

    async def test_feeds_cannot_reach_private_addresses(self) -> None:
        from core import social_import as si
        for url in ("http://127.0.0.1/feed", "http://10.0.0.5/rss", "http://169.254.169.254/latest",
                    "http://[::1]/x"):
            with self.assertRaises(si.ImportError_):
                await si._assert_public_host(url)

    def test_x_handle_is_validated(self) -> None:
        import re
        self.assertIsNone(re.fullmatch(r"[A-Za-z0-9_]{1,15}", "../2/users/me"))

    # ── reliability ──
    async def test_wipe_confirmation_survives_its_own_channel_being_deleted(self) -> None:
        import config as cfg
        from cogs.owner_cog import _WipeConfirm
        ch = MagicMock(spec=discord.TextChannel)
        ch.name, ch.position, ch.mention = "general", 2, "#general"
        fresh = MagicMock(mention="#general")
        fresh.edit = AsyncMock()
        ch.clone = AsyncMock(return_value=fresh)
        ch.delete = AsyncMock()
        i = MagicMock()
        i.user.id = cfg.OWNER_ID
        i.response.edit_message = AsyncMock()
        i.edit_original_response = AsyncMock(
            side_effect=discord.NotFound(MagicMock(status=404, reason="Not Found"), "Unknown Message"))
        await _WipeConfirm(cfg.OWNER_ID, ch).confirm.callback(i)      # must not raise
        ch.delete.assert_awaited_once()

    async def test_failed_wipe_rolls_back_the_clone(self) -> None:
        import config as cfg
        from cogs.owner_cog import _WipeConfirm
        ch = MagicMock(spec=discord.TextChannel)
        ch.name, ch.position, ch.mention = "general", 2, "#general"
        fresh = MagicMock()
        fresh.edit = AsyncMock()
        fresh.delete = AsyncMock()
        ch.clone = AsyncMock(return_value=fresh)
        ch.delete = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=403, reason="x"), "no"))
        i = MagicMock()
        i.user.id = cfg.OWNER_ID
        i.response.edit_message = AsyncMock()
        i.edit_original_response = AsyncMock()
        await _WipeConfirm(cfg.OWNER_ID, ch).confirm.callback(i)
        fresh.delete.assert_awaited_once()                           # no duplicate channel left

    async def test_guarded_loop_survives_a_bad_iteration(self) -> None:
        from core.resilience import guarded
        calls = []

        @guarded
        async def body():
            calls.append(1)
            raise RuntimeError("boom")
        with patch("core.resilience.log"):
            self.assertIsNone(await body())                          # logged, not raised
        self.assertEqual(calls, [1])

    async def test_spawned_tasks_are_kept_alive(self) -> None:
        from core import resilience
        done = asyncio.Event()

        async def work():
            done.set()
        task = resilience.spawn(work())
        self.assertIn(task, resilience._background)
        await task
        await asyncio.sleep(0)
        self.assertNotIn(task, resilience._background)

    async def test_voice_restore_waits_out_the_deploy_overlap(self) -> None:
        from cogs.music_cog import MusicCog
        bot = MagicMock()
        g_plain, g_247 = MagicMock(id=1), MagicMock(id=2)
        bot.guilds = [g_plain, g_247]
        cog = MusicCog(bot)
        stores = {1: MagicMock(get=MagicMock(return_value={})),
                  2: MagicMock(get=MagicMock(return_value={"channel_id": 77}))}
        cog._store = AsyncMock(side_effect=lambda g: stores[g.id])
        cog._rejoin = AsyncMock()
        slept = []

        async def fake_sleep(sec):
            slept.append(sec)
            self.assertIn(1, cog._restore_ready)        # servers with nothing to restore: ready at once
            self.assertNotIn(2, cog._restore_ready)     # the 24/7 one waits
            cog._rejoin.assert_not_awaited()
        with patch("config.MUSIC_RESTORE_DELAY", 25), patch("cogs.music_cog.asyncio.sleep", fake_sleep):
            await cog._restore_voice_sessions()
        self.assertEqual(slept, [25])
        cog._rejoin.assert_awaited_once_with(g_247)

    async def test_capsule_sealed_during_delivery_is_not_lost(self) -> None:
        from cogs.capsule_cog import CapsuleCog
        due = {"author_id": 1, "message": "old", "deliver_ts": 1}
        newer = {"author_id": 2, "message": "sealed mid-delivery", "deliver_ts": 9_999_999_999}
        state = {"capsules": [due]}
        store_obj = MagicMock()
        store_obj.get = MagicMock(side_effect=lambda ns, default=None: state.get(ns, default))
        store_obj.set = AsyncMock(side_effect=lambda ns, v: state.__setitem__(ns, v))
        bot = MagicMock()
        bot.guilds = [MagicMock(id=1)]
        with patch("cogs.capsule_cog.tasks.Loop.start"):
            cog = CapsuleCog(bot)

        async def deliver_one(guild, c):
            state["capsules"] = state["capsules"] + [newer]          # someone seals one right now
        cog._deliver_one = deliver_one
        with patch("cogs.capsule_cog.store.get_store", AsyncMock(return_value=store_obj)):
            await CapsuleCog.deliver.coro(cog)
        self.assertEqual(state["capsules"], [newer])

    # ── imports ──
    async def test_import_backfill_resumes_after_a_restart_and_follows_a_recreated_channel(self) -> None:
        from cogs import import_cog
        from core import social_import as si
        guild = MagicMock(id=1)
        guild.get_channel.return_value = None                         # old id is gone (channel wiped)
        channel = MagicMock(spec=discord.TextChannel)
        channel.id, channel.name = 555, "asher-posts"
        channel.send = AsyncMock()
        guild.text_channels = [channel]
        table = {"asher": {"platform": "rss", "handle": "h", "link": "l", "channel_id": 1,
                           "seen": ["a"], "history": 50, "backfill_done": False}}
        store_obj = MagicMock()
        store_obj.get = MagicMock(side_effect=lambda ns, default=None: table)
        store_obj.set = AsyncMock()
        bot = MagicMock()
        with patch("cogs.import_cog.tasks.Loop.start"):
            cog = import_cog.ImportCog(bot)
        posts = [si.Post("a", "u", "seen already", None), si.Post("b", "u", "missed", None),
                 si.Post("c", "u", "missed too", None)]
        cog._fetch = AsyncMock(return_value=posts)
        with patch("cogs.import_cog.store_mod.get_store", AsyncMock(return_value=store_obj)), \
             patch("cogs.import_cog._POST_DELAY", 0):
            await cog._check_one(guild, store_obj, "asher", table["asher"])
        cog._fetch.assert_awaited_once_with(table["asher"], 50)       # full history, not just 20
        self.assertEqual(channel.send.await_count, 2)                 # only the unseen ones
        self.assertEqual(table["asher"]["channel_id"], 555)
        self.assertTrue(table["asher"]["backfill_done"])

    # ── sports ──
    def test_team_match_is_unambiguous(self) -> None:
        from core import ava_mind, espn
        from datetime import datetime, timezone
        g = espn.Game("1", "nba", "NBA", datetime.now(timezone.utc),
                      espn.Side("Los Angeles Lakers", "LAL"), espn.Side("Los Angeles Clippers", "LAC"))
        self.assertEqual(ava_mind._match_team("LAC", g), "Los Angeles Clippers")
        self.assertEqual(ava_mind._match_team("Clippers", g), "Los Angeles Clippers")
        self.assertIsNone(ava_mind._match_team("Los Angeles", g))    # fits both — rejected

    async def test_daily_read_backs_off_then_recovers_same_day(self) -> None:
        from cogs import sports_cog
        from core.model_gateway import GatewayError
        cog = sports_cog.SportsCog.__new__(sports_cog.SportsCog)
        cog.bot = MagicMock()
        cog._retry_at, cog._fail_streak = 0.0, 0
        channel = MagicMock()
        channel.send = AsyncMock()
        store_obj = MagicMock(get=MagicMock(return_value={}), set=AsyncMock())
        cog.bot.guilds = [MagicMock()]
        cog._make_read = AsyncMock(side_effect=GatewayError("no plan"))
        with patch("cogs.sports_cog.is_post_window", return_value=True), \
             patch("cogs.sports_cog._pick_channel", return_value=channel), \
             patch("cogs.sports_cog.store_mod.get_store", AsyncMock(return_value=store_obj)), \
             patch("config.MISTRAL_API_KEY", "set"), patch("cogs.sports_cog.log"):
            run = sports_cog.SportsCog._daily.coro
            await run(cog)
            await run(cog)                                   # inside the back-off: no second call
            self.assertEqual(cog._make_read.await_count, 1)
            cog._retry_at = 0.0                              # back-off elapsed, problem fixed
            cog._make_read = AsyncMock(return_value=(discord.Embed(title="x"), ""))
            await run(cog)
        channel.send.assert_awaited_once()
        self.assertEqual(cog._fail_streak, 0)

    async def test_undelivered_quote_is_saved_for_rerun(self) -> None:
        from cogs import quote_cog
        store_obj = MagicMock(get=MagicMock(return_value={}), set=AsyncMock())
        cog = quote_cog.QuoteCog(MagicMock())
        i = MagicMock()
        i.id, i.guild = 9, MagicMock(id=10)
        i.user.id, i.user.display_name, i.user.name = 7, "A", "a"
        i.user.display_avatar.replace.return_value.read = AsyncMock(return_value=None)
        i.response.defer = AsyncMock()
        i.followup.send = AsyncMock(
            side_effect=discord.HTTPException(MagicMock(status=401, reason="x"), "Invalid Webhook Token"))
        with patch("cogs.quote_cog.store_mod.get_store", AsyncMock(return_value=store_obj)), \
             patch("cogs.quote_cog._render", AsyncMock(return_value=b"png")), \
             patch("cogs.quote_cog._SAVE_DELAY", 0.01):
            await quote_cog.QuoteCog.quote.callback(cog, i, text="late card")
            jobs = await cog._jobs(i.guild)
            await asyncio.sleep(0.03)
        self.assertEqual(jobs["7"][0]["text"], "late card")


if __name__ == "__main__":
    unittest.main(verbosity=2)
