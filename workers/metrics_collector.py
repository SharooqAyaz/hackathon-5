"""
Stage 2 — Metrics Aggregation Worker
Reads from flowforge.tickets.resolved + flowforge.tickets.escalated
Aggregates daily stats into the agent_metrics + daily_reports tables.
"""

import os
import json
import asyncio
import structlog
from datetime import datetime, timezone, date

from aiokafka import AIOKafkaConsumer

log = structlog.get_logger()

KAFKA_BOOTSTRAP  = os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
TOPIC_RESOLVED   = os.environ.get("KAFKA_TOPIC_RESOLVED",  "flowforge.tickets.resolved")
TOPIC_ESCALATED  = os.environ.get("KAFKA_TOPIC_ESCALATED", "flowforge.tickets.escalated")
CONSUMER_GROUP   = "flowforge-metrics-collector"


class MetricsWorker:
    """Aggregates resolved/escalated events into the DB."""

    def __init__(self):
        self.consumer = None
        self._counters = {
            "total":      0,
            "resolved":   0,
            "escalated":  0,
            "by_channel": {},
        }

    async def start(self):
        self.consumer = AIOKafkaConsumer(
            TOPIC_RESOLVED,
            TOPIC_ESCALATED,
            bootstrap_servers  = KAFKA_BOOTSTRAP,
            group_id           = CONSUMER_GROUP,
            auto_offset_reset  = "latest",
            enable_auto_commit = True,
            value_deserializer = lambda m: json.loads(m.decode("utf-8")),
        )
        await self.consumer.start()
        log.info("metrics_worker_ready", topics=[TOPIC_RESOLVED, TOPIC_ESCALATED])

    async def run(self):
        async for msg in self.consumer:
            payload = msg.value
            channel = payload.get("channel", "unknown")

            self._counters["total"] += 1
            self._counters["by_channel"].setdefault(channel, 0)
            self._counters["by_channel"][channel] += 1

            if payload.get("escalated"):
                self._counters["escalated"] += 1
            else:
                self._counters["resolved"] += 1

            # Every 100 events flush to DB
            if self._counters["total"] % 100 == 0:
                await self._flush_to_db()

    async def _flush_to_db(self):
        """Write aggregated counters to agent_metrics table."""
        try:
            from agent.tools import get_db_pool
            pool = await get_db_pool()
            today = date.today().isoformat()

            async with pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO agent_metrics (metric_name, metric_value, channel, dimensions)
                    VALUES
                        ('daily_total',      $1, 'all',       $4::jsonb),
                        ('daily_resolved',   $2, 'all',       $4::jsonb),
                        ('daily_escalated',  $3, 'all',       $4::jsonb)
                    ON CONFLICT DO NOTHING
                    """,
                    self._counters["total"],
                    self._counters["resolved"],
                    self._counters["escalated"],
                    json.dumps({"date": today, "by_channel": self._counters["by_channel"]}),
                )

            log.info("metrics_flushed", **self._counters)

        except Exception as e:
            log.error("metrics_flush_failed", error=str(e))

    async def stop(self):
        if self.consumer:
            await self.consumer.stop()


async def main():
    worker = MetricsWorker()
    await worker.start()
    try:
        await worker.run()
    finally:
        await worker.stop()


if __name__ == "__main__":
    asyncio.run(main())
