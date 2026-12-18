"""Replay stays ordered, and session.stop can interrupt it."""

from __future__ import annotations

import asyncio

from live_factcheck.config import Settings
from live_harness import Backend, no_live_tasks, run


def test_stop_cancels_a_realtime_replay_and_the_socket_stays_usable() -> None:
    async def scenario() -> None:
        settings = Settings(duckdb_path=":memory:")
        async with Backend(None, settings=settings) as backend:
            client = await backend.client()
            await client.send({"type": "replay.start", "fixture": "sample_debate", "pace": "realtime"})
            assert (await client.recv())["state"] == "replaying"
            await client.recv_until(lambda frame: frame["type"] == "transcript.delta")
            # The next fixture turn is seconds away; stop must not wait for it.
            await client.send({"type": "session.stop"})
            stopped = await client.recv_until(lambda frame: frame["type"] == "session.status")
            assert stopped["state"] == "stopped" and stopped["detail"] == "stopped"
            await no_live_tasks(connected=True)
            await client.send({"type": "nope"})
            assert (await client.recv())["code"] == "invalid_message"
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_second_replay_on_the_same_socket_is_busy_even_before_the_first_finishes() -> None:
    async def scenario() -> None:
        settings = Settings(duckdb_path=":memory:")
        async with Backend(None, settings=settings) as backend:
            client = await backend.client()
            await client.send({"type": "replay.start", "fixture": "sample_debate", "pace": "realtime"})
            await client.send({"type": "replay.start", "fixture": "sample_debate", "pace": "instant"})
            busy = await client.recv_until(lambda frame: frame["type"] == "error")
            assert busy["code"] == "session_busy"
            await client.send({"type": "session.stop"})
            await client.recv_until(lambda frame: frame["type"] == "session.status" and frame["state"] == "stopped")
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_instant_replay_over_the_new_outbox_keeps_merge_before_contradiction() -> None:
    async def scenario() -> None:
        async with Backend(None, settings=Settings(duckdb_path=":memory:")) as backend:
            client = await backend.client()
            await client.send({"type": "replay.start", "fixture": "sample_debate", "pace": "instant"})
            frames = []
            while True:
                frame = await client.recv()
                frames.append(frame)
                if frame["type"] == "session.status" and frame["state"] == "stopped":
                    break
            merge_at = next(i for i, f in enumerate(frames) if f["type"] == "speakers.merged")
            contradiction_at = next(i for i, f in enumerate(frames) if f.get("kind") == "possible_contradiction")
            assert contradiction_at > merge_at
            assert frames[-1]["detail"] == "replay complete"
            await client.close()
        await no_live_tasks()

    run(scenario)
