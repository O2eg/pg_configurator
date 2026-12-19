"""Boot-smoke generated configurations in official PostgreSQL images.

The configuration is produced twice: by the Python reference and by the
JavaScript build. The differential suites already prove the two agree; this
proves the agreed answer actually starts a server, and it does so for whichever
producer generated it.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from pg_configurator.configurator import PGConfigurator

ROOT = Path(__file__).resolve().parents[2]
JS_CLI = ROOT / "web" / "bin" / "pg-configurator.mjs"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("PG_CONFIGURATOR_DOCKER_INTEGRATION") != "1",
        reason="set PG_CONFIGURATOR_DOCKER_INTEGRATION=1 to run Docker integration tests",
    ),
]


ALL_VERSIONS = tuple(PGConfigurator.known_versions)


def requested_versions() -> tuple[str, ...]:
    requested = os.environ.get("PG_CONFIGURATOR_DOCKER_VERSIONS")
    if not requested:
        return ALL_VERSIONS
    selected = tuple(item.strip() for item in requested.split(",") if item.strip())
    unknown = sorted(set(selected) - set(ALL_VERSIONS))
    if unknown:
        raise ValueError(
            "Unknown versions in PG_CONFIGURATOR_DOCKER_VERSIONS: " + ", ".join(unknown)
        )
    return selected


def python_configuration(version: str, **overrides) -> dict[str, str]:
    configurator = PGConfigurator(
        SimpleNamespace(output_file_name="", debug_mode=False), ext_params=[]
    )
    return configurator.make_conf(
        "8",
        "16Gi",
        pg_version=version,
        replication_mode=overrides.pop("replication_mode", "physical"),
        **overrides,
    )


def javascript_configuration(version: str, **overrides) -> dict[str, str]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    command = [
        node,
        str(JS_CLI),
        "--db-cpu=8",
        "--db-ram=16Gi",
        f"--pg-version={version}",
        "--replication-mode=" + overrides.pop("replication_mode", "physical"),
        "--output-format=json",
    ]
    command.extend(f"--{name.replace('_', '-')}={value}" for name, value in overrides.items())
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)["postgresql_conf"]


PRODUCERS = {"python": python_configuration, "javascript": javascript_configuration}


def boot_configuration(
    version: str, config_path: Path, query: str, *, setup: str = ""
) -> subprocess.CompletedProcess:
    commands = [
        "initdb -D /tmp/pgdata -A trust >/dev/null",
        "cp /tmp/generated.conf /tmp/pgdata/postgresql.auto.conf",
        "pg_ctl -D /tmp/pgdata -o '-c listen_addresses=' -w start >/dev/null",
    ]
    if version in ("18", "19"):
        # Wait until a new connection observes the reload before checking pending_restart.
        commands.extend(
            [
                'loaded=$(psql -XAt -c "SELECT pg_conf_load_time()")',
                "pg_ctl -D /tmp/pgdata reload >/dev/null",
                'for i in {1..50}; do now=$(psql -XAt -c "SELECT pg_conf_load_time()"); '
                '[ "$now" != "$loaded" ] && break; sleep 0.1; done',
                'test "$now" != "$loaded"',
            ]
        )
    if setup:
        commands.append("bash -ec " + shlex.quote(setup))
    commands.extend(
        [
            f"psql -X -v ON_ERROR_STOP=1 -At -c {shlex.quote(query)}",
            "pg_ctl -D /tmp/pgdata -m fast -w stop >/dev/null",
        ]
    )
    script = " && ".join(commands)
    return subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--user",
            "postgres",
            "--entrypoint",
            "bash",
            "-v",
            f"{config_path}:/tmp/generated.conf:ro",
            f"postgres:{version}",
            "-c",
            script,
        ],
        timeout=120,
        check=False,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("producer", sorted(PRODUCERS))
@pytest.mark.parametrize("version", requested_versions())
def test_generated_base_configuration_boots(version: str, producer: str, tmp_path: Path) -> None:
    config = PRODUCERS[producer](version)
    config_path = tmp_path / f"postgresql-{version.replace('.', '_')}-{producer}.conf"
    config_path.write_text(
        "\n".join(f"{name} = {value}" for name, value in config.items()) + "\n",
        encoding="utf-8",
    )

    query = (
        "SELECT current_setting('server_version'), "
        "current_setting('full_page_writes'), current_setting('fsync')"
    )
    if version == "19":
        query += (
            ", current_setting('max_locks_per_transaction'), current_setting('jit'), "
            "current_setting('io_min_workers'), current_setting('io_max_workers'), "
            "current_setting('autovacuum_max_parallel_workers'), "
            "current_setting('log_autoanalyze_min_duration'), current_setting('auto_explain.log_io')"
        )
    if version in ("18", "19"):
        query += (
            ", (SELECT count(*) FROM pg_settings WHERE pending_restart AND name <> 'listen_addresses'), "
            "(SELECT count(*) FROM pg_file_settings WHERE error IS NOT NULL "
            "AND sourcefile LIKE '%/postgresql.auto.conf')"
        )
    result = boot_configuration(version, config_path, query)

    assert result.returncode == 0, result.stderr
    assert "|on|on" in result.stdout
    if version in ("18", "19"):
        assert result.stdout.strip().endswith("|0|0"), result.stdout
    if version == "19":
        assert result.stdout.strip().endswith("|256|off|2|8|1|5s|on|0|0"), result.stdout


@pytest.mark.parametrize("producer", sorted(PRODUCERS))
def test_quoted_standby_name_is_one_safe_setting(producer: str, tmp_path: Path) -> None:
    standby_names = '"standby\'one\\west"'
    config = PRODUCERS[producer]("18", synchronous_standby_names=standby_names)
    config_path = tmp_path / f"postgresql-18-quoted-{producer}.conf"
    config_path.write_text(
        "\n".join(f"{name} = {value}" for name, value in config.items()) + "\n",
        encoding="utf-8",
    )

    result = boot_configuration(
        "18",
        config_path,
        "SELECT current_setting('synchronous_standby_names'), "
        "current_setting('full_page_writes'), current_setting('fsync')",
    )

    assert result.returncode == 0, result.stderr
    assert '"standby\'one\\west"|on|on' in result.stdout


def test_pg18_metadata_matches_runtime_context() -> None:
    configurator = PGConfigurator(
        SimpleNamespace(output_file_name="", debug_mode=False), ext_params=[]
    )
    configurator.make_conf("8", "16Gi", pg_version="18")

    assert configurator.last_parameter_details["io_workers"]["context"] == "sighup"
    assert "io_max_concurrency" not in configurator.last_parameter_details
    assert configurator.last_parameter_details["max_logical_replication_workers"]["context"] == (
        "postmaster"
    )


# Two databases in one disposable cluster, communicating over a Unix socket.
# Pre-create the slots outside CREATE SUBSCRIPTION to avoid a same-cluster wait.
REPLICATE_17_TABLES = r"""
sql() { psql -X -v ON_ERROR_STOP=1 -At -d "$1" -c "$2"; }
sql postgres 'CREATE DATABASE subscriber' >/dev/null
for i in {1..17}; do
    sql postgres "CREATE TABLE t$i(n int PRIMARY KEY); CREATE PUBLICATION pub$i FOR TABLE t$i" >/dev/null
    sql postgres "SELECT pg_create_logical_replication_slot('sub$i','pgoutput')" >/dev/null
    sql subscriber "CREATE TABLE t$i(n int PRIMARY KEY)" >/dev/null
    sql subscriber "CREATE SUBSCRIPTION sub$i CONNECTION 'host=/var/run/postgresql dbname=postgres user=postgres'
        PUBLICATION pub$i WITH (create_slot=false, copy_data=false)" >/dev/null
done
read_all=""
for i in {1..17}; do
    sql postgres "INSERT INTO t$i VALUES ($i)" >/dev/null
    read_all="${read_all}SELECT n FROM t$i WHERE n=$i UNION ALL "
done
for attempt in {1..100}; do
    state=$(sql subscriber "SELECT count(*),
        (SELECT count(*) FROM pg_stat_subscription WHERE pid IS NOT NULL),
        (SELECT count(*) FROM pg_replication_origin_status)
        FROM (${read_all}SELECT NULL WHERE FALSE) received")
    if [ "$state" = "17|17|17" ]; then exit 0; fi
    sleep 0.2
done
echo "Expected 17 rows, workers and origins. Observed $state" >&2
exit 1
"""


@pytest.mark.parametrize("producer", sorted(PRODUCERS))
@pytest.mark.parametrize("version", [v for v in requested_versions() if v in ("18", "19")])
def test_subscriber_state_and_small_memory_settings(version, producer, tmp_path):
    """Exercise all 17 logical subscriptions and read back sizes in server units."""
    config = PRODUCERS[producer](
        version,
        replication_mode="logical",
        logical_subscription_count=17,
        replica_outage_tolerance=172800,
        peak_wal_rate="32Ki",
        shared_buffers_part=0.00005,
        maintenance_mem_part=0.0001,
    )
    path = tmp_path / "postgresql.conf"
    path.write_text("".join(f"{key} = {value}\n" for key, value in config.items()))
    result = boot_configuration(
        version,
        path,
        """
        SELECT (SELECT count(*) FROM pg_replication_origin_status),
               current_setting('max_logical_replication_workers')::int > 17,
               (SELECT setting::int > 172800 FROM pg_settings WHERE name='idle_replication_slot_timeout'),
               pg_size_bytes(current_setting('shared_buffers')),
               pg_size_bytes(current_setting('vacuum_buffer_usage_limit')),
               pg_size_bytes(current_setting('maintenance_work_mem')) * 4
                 + pg_size_bytes(current_setting('autovacuum_work_mem')) * 3,
               (SELECT count(*) FROM pg_file_settings WHERE error IS NOT NULL
                 AND sourcefile LIKE '%/postgresql.auto.conf');
        """,
        setup=REPLICATE_17_TABLES,
    )
    assert result.returncode == 0, result.stderr
    origins, workers, timeout, shared, vacuum, memory, errors = result.stdout.splitlines()[
        -1
    ].split("|")
    assert (origins, workers, timeout, errors) == ("17", "t", "t", "0")
    assert int(shared) == 92 * 8192
    assert int(vacuum) == 128 * 1024
    available = 16 * 1024**3 * 0.9 - 256 * 1024**2
    assert 0.98 * available * 0.0001 <= int(memory) <= available * 0.0001
