import asyncio
import logging
import os

from band import Agent, AgentConfig, SessionConfig
from band.core import AgentToolsProtocol, SimpleAdapter
from band.core.types import ConflictPolicy, HistoryProvider, PlatformMessage
from dotenv import find_dotenv, load_dotenv

from .engine import CheckReport, run_check
from .memory import MATURE_BANK, MemoryUnavailable, connect_memory_async
from .migration import MIGRATION, retain_migration


class BandUnavailable(RuntimeError):
    pass


def _report_message(report: CheckReport) -> str:
    lines = [f"GhostSpec: {report.verdict} (compatibility {report.compatibility})."]
    if report.migration:
        event = report.migration
        lines.append(f"{event.event_id}: {event.consumer} v{event.retired_version} retired.")
    for check in report.checks:
        proposal = check.proposal
        before, after = check.before, check.after
        before_result = f"{before.status} (exit {before.process.returncode})" if before.process else before.status
        after_result = f"{after.status} (exit {after.process.returncode})" if after.process else after.status
        lines.append(
            f"{proposal.consumer} v{proposal.version} [{', '.join(proposal.evidence_ids)}]: "
            f"pytest before {before_result}, after {after_result}."
        )
    if not report.checks:
        sources = ", ".join(event.event_id for event in report.evidence) or "none"
        lines.append(f"Evidence: {sources}. No regression test ran.")
    if report.memory_error or (report.reasoning and report.reasoning.error):
        lines.append("Provider health: DEGRADED.")
    return "\n".join(lines)


class GhostSpecAdapter(SimpleAdapter[HistoryProvider]):
    def __init__(self, agent_id: str, authorized_identity: str, authorized_room: str) -> None:
        super().__init__()
        self.agent_id = agent_id
        self.authorized_identity = authorized_identity
        self.authorized_room = authorized_room

    async def on_started(self, agent_name: str, agent_description: str) -> None:
        if agent_name != "GhostSpec":
            raise BandUnavailable("The configured Band agent must be named GhostSpec.")
        await super().on_started(agent_name, agent_description)

    def _command(self, msg: PlatformMessage) -> str:
        if msg.message_type != "text" or not isinstance(msg.metadata, dict):
            return ""
        mentions = msg.metadata.get("mentions")
        if not isinstance(mentions, list):
            return ""
        mention = next(
            (item for item in mentions if isinstance(item, dict) and item.get("id") == self.agent_id),
            None,
        )
        if mention is None:
            return ""
        tokens = msg.content.split()
        labels = {"@ghostspec", f"@[[{self.agent_id}]]".casefold()}
        if isinstance(mention.get("handle"), str) and mention["handle"]:
            labels.add("@" + mention["handle"].lstrip("@").casefold())
        if not tokens:
            return ""
        target = tokens[0].casefold()
        if target not in labels and not (target.startswith("@") and target.endswith("/ghostspec")):
            return ""
        return " ".join(tokens[1:]).casefold()

    async def on_message(
        self, msg: PlatformMessage, tools: AgentToolsProtocol, history: HistoryProvider,
        participants_msg: str | None, contacts_msg: str | None, *, is_session_bootstrap: bool, room_id: str,
    ) -> None:
        command = (
            self._command(msg)
            if msg.room_id == room_id and msg.sender_id and msg.sender_id != self.agent_id
            else ""
        )
        if command == "check":
            report = await asyncio.to_thread(run_check, MATURE_BANK)
            reply = _report_message(report)
        elif command == "confirm mig-92":
            if (
                not self.authorized_identity or not self.authorized_room or msg.sender_type != "User"
                or msg.sender_id != self.authorized_identity or room_id != self.authorized_room
            ):
                reply = "MIG-92 confirmation denied for this Band user or room."
            else:
                try:
                    async with connect_memory_async() as client:
                        created = await retain_migration(client)
                except MemoryUnavailable as error:
                    reply = f"DEGRADED: {error}"
                else:
                    action = "recorded" if created else "already recorded"
                    reply = f"MIG-92 {action}. {MIGRATION.description}"
        else:
            await tools.no_reply("No supported GhostSpec command.")
            return
        await tools.send_message(content=reply, mentions=[{"id": msg.sender_id}])


async def run_band() -> None:
    env_file = find_dotenv(usecwd=True)
    if env_file:
        load_dotenv(env_file)
    names = ("BAND_AGENT_ID", "BAND_API_KEY", "BAND_AUTHORIZED_IDENTITY", "BAND_AUTHORIZED_ROOM")
    agent_id, key, identity, room = (os.getenv(name, "").strip() for name in names)
    if not all((agent_id, key, identity, room)):
        raise BandUnavailable(f"Set {', '.join(names)} before starting Band.")
    logging.getLogger("band").setLevel(logging.ERROR)
    try:
        agent = Agent.create(
            GhostSpecAdapter(agent_id, identity, room), agent_id=agent_id, api_key=key,
            config=AgentConfig(conflict_policy=ConflictPolicy.REJECT),
            session_config=SessionConfig(max_message_retries=1, max_cycle_seconds=240),
        )
        try:
            async with asyncio.timeout(30):
                await agent.start()
            print("GhostSpec connected to Band. Press Ctrl+C to stop.", flush=True)
            await agent.run_forever(install_signal_handlers=False)
        finally:
            await agent.stop(timeout=10)
    except BandUnavailable:
        raise
    except Exception as error:
        raise BandUnavailable(f"Band connection or runtime failed ({type(error).__name__}).") from None
