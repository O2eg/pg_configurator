"""An independently serializable result of one configuration calculation."""

import copy
import datetime

from pg_configurator.orchestration import artifact_hash
from pg_configurator.version import __version__


class Configuration(dict):
    """A settings mapping with its own snapshot, independent of the generator."""

    def __init__(self, settings, **metadata):
        super().__init__(settings)
        self._metadata = copy.deepcopy(metadata)

    def build_artifact(self):
        parameters = self._metadata["parameters"]
        settings = {name: item["value"] for name, item in parameters.items()}
        if settings != self:
            raise ValueError("Configuration changed after calculation, regenerate before exporting")
        artifact = {
            "schema_version": "pg_configurator/v2",
            "kind": "PostgreSQLConfiguration",
            "generator": {"name": "pg-configurator", "version": __version__},
            "generated_at": datetime.datetime.now(datetime.timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
            **copy.deepcopy(self._metadata),
            "postgresql_conf": settings,
        }
        artifact["artifact_hash"] = artifact_hash(artifact)
        return artifact
