"""Verbal-entrapment watch — 24/7 passive detection + `/rerunintel` on-demand scan.

Watches for messages that try to *trap people with words* — baiting admissions,
fishing for identifying or incriminating details, false "off the record" pressure,
coercion. It reports the **tactic** with a confidence estimate and the evidence; it
never identifies who a person is or who they work for (a bot cannot know that, and
asserting it would be a false accusation). Per the aureon epistemic firewall:
observation → possible interpretation → uncertainty, and an estimate is never a
verdict.

Passive detection (when INTEL_WATCH_ENABLED) alerts moderators privately in the
mod-alerts channel — it does not call anyone out in public. `/rerunintel` lets a
mod re-scan recent messages and get the same evidence-based report on demand.
"""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

import config
from core import entrapment, modalert, owner

log = logging.getLogger("zafven.intel")

_DISCLAIMER = ("_tactics observed in the words, not conclusions about anyone's identity. "
               "this is a calibrated estimate, not proof — treat it as a prompt to look, not a verdict._")


def _frame(findings: list[entrapment.Finding]) -> str:
    lines = []
    for f in sorted(findings, key=lambda x: -x.confidence):
        lines.append(f"• **{f.tactic}** (~{f.confidence:.2f}) — \"{f.evidence}\"\n"
                     f"  ↳ {entrapment.advice(f.tactic)}")
    return "\n".join(lines)


class IntelCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # ── 24/7 passive watch → private mod alert (never a public accusation) ──
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if not config.INTEL_WATCH_ENABLED or message.author.bot or message.guild is None:
            return
        if owner.is_protected(message.author.id) or not message.content.strip():
            return
        findings = [f for f in entrapment.scan(message.content)
                    if f.confidence >= config.INTEL_ALERT_THRESHOLD]
        if not findings:
            return
        channel = await modalert.get_alert_channel(message.guild)
        if channel is None:
            return
        ping, mentions = modalert.mod_ping(message.guild)
        embed = discord.Embed(
            title="🪤 possible verbal-entrapment tactic",
            description=(f"in {message.channel.mention} — from {message.author.mention} "
                         f"(`{message.author.id}`):\n\n{_frame(findings)}\n\n{_DISCLAIMER}"),
            color=discord.Color.orange())
        try:
            await channel.send(content=ping, embed=embed, allowed_mentions=mentions)
        except discord.HTTPException:
            pass

    # ── /rerunintel — re-scan recent messages on demand ───────────────────
    @app_commands.command(
        name="rerunintel",
        description="Re-scan recent messages for word-trap / entrapment tactics (mods).")
    @app_commands.describe(limit="How many recent messages to scan (default 100, max 500).")
    @app_commands.guild_only()
    @app_commands.checks.has_permissions(manage_messages=True)
    async def rerunintel(self, interaction: discord.Interaction, limit: int = 100) -> None:
        limit = max(10, min(limit, 500))
        await interaction.response.defer(ephemeral=True, thinking=True)
        hits: list[tuple[discord.Message, list[entrapment.Finding]]] = []
        try:
            async for msg in interaction.channel.history(limit=limit):
                if msg.author.bot or not msg.content.strip():
                    continue
                findings = entrapment.scan(msg.content)
                if findings:
                    hits.append((msg, findings))
        except discord.HTTPException:
            await interaction.followup.send("couldn't read the channel history here.", ephemeral=True)
            return

        if not hits:
            await interaction.followup.send(
                f"scanned the last {limit} messages — no entrapment tactics stood out. "
                "clean, as far as the words go.", ephemeral=True)
            return

        blocks = []
        for msg, findings in hits[:10]:
            who = f"{msg.author.display_name} (`{msg.author.id}`)"
            top = max(findings, key=lambda f: f.confidence)
            blocks.append(f"[{msg.created_at:%H:%M}] {who} — jump: {msg.jump_url}\n{_frame([top])}")
        embed = discord.Embed(
            title="🪤 entrapment re-scan",
            description=(f"scanned {limit} messages · {len(hits)} flagged (showing up to 10):\n\n"
                         + "\n\n".join(blocks) + f"\n\n{_DISCLAIMER}"),
            color=discord.Color.orange())
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(IntelCog(bot))
