import json
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_publish_document_ingest_sends_aiokafka_compatible_record():
    from src.kafka_utils import publish_document_ingest

    producer = AsyncMock()
    await publish_document_ingest(
        producer,
        doc_id="doc-1",
        job_id="job-1",
        tenant_id="tenant-1",
        source_path="r2://bucket/doc.pdf",
        document_type="clinical_note",
        embedding_model="test-model",
        chunk_size=512,
        chunk_overlap=50,
    )

    producer.send_and_wait.assert_awaited_once()
    kwargs = producer.send_and_wait.await_args.kwargs
    assert kwargs["topic"] == "doc-ingest"
    assert kwargs["key"] == b"tenant-1"
    assert isinstance(kwargs["value"], bytes)
    assert kwargs["headers"][0][0] == "correlation-id"
    assert isinstance(kwargs["headers"][0][0], str)
    assert isinstance(kwargs["headers"][0][1], bytes)

    payload = json.loads(kwargs["value"].decode("utf-8"))
    assert payload["doc_id"] == "doc-1"
    assert payload["job_id"] == "job-1"
    assert payload["tenant_id"] == "tenant-1"
    assert payload["source"] == {"r2_uri": "r2://bucket/doc.pdf"}
    assert kwargs["headers"][0][1].decode("utf-8") == payload["correlation_id"]
