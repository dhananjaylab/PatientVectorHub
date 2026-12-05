from unittest.mock import patch

from src.config import settings
from src.main import _kafka_producer_kwargs


def test_kafka_mtls_producer_loads_client_certificate_and_key():
    with (
        patch.multiple(
            settings,
            KAFKA_BROKERS="broker.example.com:9093",
            KAFKA_SECURITY_PROTOCOL="SSL",
            KAFKA_USERNAME="",
            KAFKA_PASSWORD="",
            KAFKA_SSL_CAFILE="/certs/ca.pem",
            KAFKA_SSL_CERTFILE="/certs/client.pem",
            KAFKA_SSL_KEYFILE="/certs/client.key",
        ),
        patch("aiokafka.helpers.create_ssl_context") as create_ssl_context,
    ):
        kwargs = _kafka_producer_kwargs()

    create_ssl_context.assert_called_once_with(
        cafile="/certs/ca.pem",
        certfile="/certs/client.pem",
        keyfile="/certs/client.key",
    )
    assert kwargs["security_protocol"] == "SSL"
    assert kwargs["ssl_context"] is create_ssl_context.return_value
