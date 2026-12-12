from dataclasses import dataclass
import os
import re

import numpy as np
import psycopg

from app.protocol import ProtocolError, decode_pixels


@dataclass(frozen=True, repr=False)
class FeatureStore:
    host: str
    port: int
    database: str
    user: str
    password: str

    @classmethod
    def from_env(cls) -> "FeatureStore | None":
        host = os.getenv("FEATURE_DB_HOST")
        if not host:
            return None
        port = int(os.getenv("FEATURE_DB_PORT", "5432"))
        if not 1 <= port <= 65535:
            raise ValueError("Invalid feature database port")
        keys = ("FEATURE_DB_NAME", "FEATURE_DB_USER", "FEATURE_DB_PASSWORD")
        values = [os.getenv(key) for key in keys]
        if not all(values):
            raise ValueError("Missing feature database configuration")
        return cls(host, port, *values)

    def image(self, feature_id: str) -> np.ndarray:
        try:
            with psycopg.connect(
                host=self.host, port=self.port, dbname=self.database, user=self.user,
                password=self.password, connect_timeout=3, autocommit=True,
                options="-c statement_timeout=1500 -c default_transaction_read_only=on",
            ) as connection:
                row = connection.execute(
                    "SELECT pixels FROM public.digit_features WHERE feature_id = %s",
                    (feature_id,),
                ).fetchone()
        except psycopg.Error:
            raise ProtocolError("Feature database unavailable", 503) from None
        if row is None:
            raise ProtocolError("Unknown feature_id", 404)
        try:
            return decode_pixels(row[0])
        except ProtocolError:
            raise ProtocolError("Stored feature vector is invalid", 502) from None


def requested_feature(body: dict) -> str | None:
    if "parameters" not in body:
        return None
    parameters = body["parameters"]
    if not isinstance(parameters, dict):
        raise ProtocolError("Expected a parameters object")
    if "feature_id" not in parameters:
        return None
    value = parameters["feature_id"]
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value):
        raise ProtocolError("Invalid feature_id")
    return value
