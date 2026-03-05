"""
============================================================
Stage 2 — Kafka Message Processor Worker
FlowForge Customer Success FTE

Consumes from Kafka topic: flowforge.tickets.inbound
Runs the agent on each message
Publishes results to:  flowforge.tickets.resolved
                       flowforge.tickets.escalated

Designed to scale horizontally — one pod per Kafka partition.
============================================================
"""

import os
import json
import asyncio
import signal
import structlog
from typing import Optional

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
from aiokafka.errors import KafkaConnectionError, CommitFailedError

from agent.customer_success_agent import process_customer_message

log = structlog.get_logger()

# ============================================================
# KAFKA TOPICS
# ============================================================

TOPIC_INBOUND   = os.environ.get("KAFKA_TOPIC_INBOUND",  "flowforge.tickets.inbound")
TOPIC_RESOLVED  = os.environ.get("KAFKA_TOPIC_RESOLVED", "flowforge.tickets.resolved")
TOPIC_ESCALATED = os.environ.get("KAFKA_TOPIC_ESCALATED","flowforge.tickets.escalated")
TOPIC_DLQ       = os.environ.get("KAFKA_TOPIC_DLQ",      "flowforge.tickets.dlq")

KAFKA_BOOTSTRAP = os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
CONSUMER_GROUP  = os.environ.get("KAFKA_CONSUMER_GROUP",   "flowforge-fte-workers")

# ============================================================
# MESSAGE SCHEMA (inbound)
# ============================================================
#
# {
#   "message_content": "I can't log in...",
#   "channel":         "whatsapp" | "email" | "web_form",
#   "customer_id":     "phone:+15551234567",
#   "customer_name":   "Sarah Mitchell",     (optional)
#   "customer_email":  "sarah@acme.com",     (optional)
#   "customer_phone":  "+15551234567",        (optional)
#   "plan":            "Business",            (optional)
#   "subject":         "Login issue",         (optional)
#   "source_ref":      "MSG-SID-xxx",        (tracing)
# }
#


# ============================================================
# WORKER CLASS
# ============================================================

class MessageProcessorWorker:
    """
    Kafka consumer worker that processes one inbound customer
    message at a time through the AI agent pipeline.
    """

    def __init__(self):
        self.consumer: Optional[AIOKafkaConsumer] = None
        self.producer: Optional[AIOKafkaProducer] = None
        self._running = False
        self._tasks_in_flight = 0
        self.MAX_CONCURRENT = int(os.environ.get("WORKER_CONCURRENCY", "5"))

    # ── lifecycle ──────────────────────────────────────────

    async def start(self):
        log.info("worker_starting",
                 topic=TOPIC_INBOUND,
                 group=CONSUMER_GROUP,
                 bootstrap=KAFKA_BOOTSTRAP)

        self.consumer = AIOKafkaConsumer(
            TOPIC_INBOUND,
            bootstrap_servers    = KAFKA_BOOTSTRAP,
            group_id             = CONSUMER_GROUP,
            auto_offset_reset    = "earliest",
            enable_auto_commit   = False,        # Manual commit after processing
            value_deserializer   = lambda m: json.loads(m.decode("utf-8")),
            key_deserializer     = lambda k: k.decode("utf-8") if k else None,
            max_poll_records     = 10,
            session_timeout_ms   = 30_000,
            heartbeat_interval_ms= 10_000,
        )

        self.producer = AIOKafkaProducer(
            bootstrap_servers  = KAFKA_BOOTSTRAP,
            value_serializer   = lambda v: json.dumps(v).encode("utf-8"),
            key_serializer     = lambda k: k.encode("utf-8") if k else None,
            acks               = "all",          # Wait for all replicas
            enable_idempotence = True,
        )

        await self.consumer.start()
        await self.producer.start()
        self._running = True
        log.info("worker_ready")

    async def stop(self):
        log.info("worker_stopping")
        self._running = False
        # Wait for in-flight tasks
        while self._tasks_in_flight > 0:
            log.info("waiting_for_inflight", count=self._tasks_in_flight)
            await asyncio.sleep(0.5)
        if self.consumer:
            await self.consumer.stop()
        if self.producer:
            await self.producer.stop()
        log.info("worker_stopped")

    # ── main consume loop ──────────────────────────────────

    async def run(self):
        semaphore = asyncio.Semaphore(self.MAX_CONCURRENT)

        async for msg in self.consumer:
            if not self._running:
                break

            log.info("kafka_received",
                     topic     = msg.topic,
                     partition = msg.partition,
                     offset    = msg.offset,
                     key       = msg.key)

            payload = msg.value
            if not isinstance(payload, dict):
                log.warning("kafka_invalid_payload", offset=msg.offset)
                await self._commit(msg)
                continue

            async with semaphore:
                self._tasks_in_flight += 1
                try:
                    await self._process_message(payload, msg)
                finally:
                    self._tasks_in_flight -= 1

    # ── per-message processing ─────────────────────────────

    async def _process_message(self, payload: dict, kafka_msg):
        """Run agent pipeline for one inbound message."""
        customer_id = payload.get("customer_id", "unknown")
        channel     = payload.get("channel", "unknown")
        source_ref  = payload.get("source_ref", "")

        log.info("processing_message",
                 customer_id = customer_id,
                 channel     = channel,
                 source_ref  = source_ref)

        try:
            result = await process_customer_message(
                message_content      = payload.get("message_content", ""),
                channel              = channel,
                customer_id          = customer_id,
                customer_name        = payload.get("customer_name"),
                customer_email       = payload.get("customer_email"),
                customer_phone       = payload.get("customer_phone"),
                plan                 = payload.get("plan"),
                subject              = payload.get("subject"),
                conversation_history = payload.get("conversation_history"),
            )

            await self._publish_result(result, payload, source_ref)
            await self._commit(kafka_msg)

            log.info("message_processed",
                     customer_id = customer_id,
                     ticket_id   = result.get("ticket_id"),
                     escalated   = result.get("escalated"),
                     success     = result.get("success"))

        except Exception as e:
            log.error("message_processing_failed",
                      customer_id = customer_id,
                      error       = str(e))
            await self._send_to_dlq(payload, str(e))
            await self._commit(kafka_msg)

    # ── publish result ─────────────────────────────────────

    async def _publish_result(self, result: dict, original: dict, source_ref: str):
        """Publish agent result to the appropriate output topic."""
        output = {
            "customer_id":   original.get("customer_id"),
            "channel":       original.get("channel"),
            "source_ref":    source_ref,
            "ticket_id":     result.get("ticket_id"),
            "response_text": result.get("response_text"),
            "escalated":     result.get("escalated", False),
            "success":       result.get("success", False),
            "tool_calls":    result.get("tool_calls_made", []),
        }

        topic = TOPIC_ESCALATED if result.get("escalated") else TOPIC_RESOLVED
        key   = original.get("customer_id", "unknown")

        await self.producer.send_and_wait(topic, value=output, key=key)
        log.info("result_published", topic=topic, ticket_id=result.get("ticket_id"))

    # ── dead-letter queue ──────────────────────────────────

    async def _send_to_dlq(self, payload: dict, error: str):
        """Send failed message to DLQ for manual review."""
        dlq_payload = {
            **payload,
            "_dlq_error":     error,
            "_dlq_timestamp": _utc_now(),
        }
        key = payload.get("customer_id", "unknown")
        try:
            await self.producer.send_and_wait(TOPIC_DLQ, value=dlq_payload, key=key)
            log.info("dlq_sent", customer_id=key)
        except Exception as e:
            log.error("dlq_send_failed", error=str(e))

    # ── commit offset ──────────────────────────────────────

    async def _commit(self, msg):
        try:
            await self.consumer.commit()
        except CommitFailedError as e:
            log.warning("commit_failed", error=str(e))


# ============================================================
# METRICS HELPER WORKER  (runs alongside main loop)
# ============================================================

class MetricsCollector:
    """
    Periodically logs throughput metrics.
    In production: push to Prometheus / Datadog.
    """

    def __init__(self, worker: MessageProcessorWorker):
        self.worker      = worker
        self._messages   = 0
        self._errors     = 0
        self._escalations = 0

    async def run(self):
        while True:
            await asyncio.sleep(60)
            log.info("worker_metrics",
                     messages_processed = self._messages,
                     errors             = self._errors,
                     escalations        = self._escalations,
                     in_flight          = self.worker._tasks_in_flight)


# ============================================================
# ENTRY POINT
# ============================================================

async def main():
    worker = MessageProcessorWorker()

    # Graceful shutdown on SIGTERM / SIGINT
    loop = asyncio.get_running_loop()

    async def _shutdown():
        await worker.stop()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, lambda: asyncio.create_task(_shutdown()))
        except NotImplementedError:
            pass  # Windows doesn't support add_signal_handler

    # Retry connection on startup
    max_retries = int(os.environ.get("WORKER_STARTUP_RETRIES", "10"))
    for attempt in range(1, max_retries + 1):
        try:
            await worker.start()
            break
        except KafkaConnectionError as e:
            wait = min(2 ** attempt, 60)
            log.warning("kafka_connect_retry",
                        attempt=attempt,
                        max=max_retries,
                        wait_seconds=wait,
                        error=str(e))
            if attempt >= max_retries:
                raise
            await asyncio.sleep(wait)

    try:
        await worker.run()
    finally:
        await worker.stop()


def _utc_now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


if __name__ == "__main__":
    import structlog
    structlog.configure(
        processors=[
            structlog.stdlib.add_log_level,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ]
    )
    asyncio.run(main())
