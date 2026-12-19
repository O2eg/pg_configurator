"""Regression cases for failures observed on PostgreSQL 18 and 19."""

import copy
import io
import json
from types import SimpleNamespace

import pytest

from pg_configurator import PGConfigurator
from pg_configurator.__main__ import main
from pg_configurator.conf_common import common_alg_set
from pg_configurator.configurator import _write_output


@pytest.fixture
def pgc():
    return PGConfigurator(SimpleNamespace(debug=False, output_file_name=""), None)


def generate(pgc, version="19", **options):
    return pgc.make_conf("8", "16Gi", pg_version=version, **options)


@pytest.mark.parametrize(
    "names",
    [
        "ANY (s1,s2)",
        "0 (s1)",
        "ANY 7 (*)",
        "(s1)",
        "a,,b",
        '""',
        "FIRST",
        "ANY 1 ()",
        "1 (x,)",
        '2 ("a,b")',
        '2 ("A",a)',
        "a b",
        "a-b",
        '"unfinished',
    ],
)
def test_bad_quorum(pgc, names):
    with pytest.raises(ValueError, match="synchronous_standby_names"):
        generate(pgc, synchronous_standby_names=names, replica_count=2)


def test_quorum_topology_and_quotes(pgc):
    with pytest.raises(ValueError, match="synchronous_standby_names"):
        generate(pgc, synchronous_standby_names="ANY 2 (*)")
    names = 'ANY 2 ("a,(""b)", "FIRST", 42)'
    assert (
        generate(pgc, synchronous_standby_names=names, replica_count=3)["synchronous_standby_names"]
        == f"'{names}'"
    )
    assert generate(pgc, synchronous_standby_names="2 (*)", replica_count=2)
    assert generate(pgc, "9.6", synchronous_standby_names="1 (a,b)")


@pytest.mark.parametrize("version", ["17", "18", "19"])
def test_subscriber_capacity(pgc, version):
    options = dict(replication_mode="logical", logical_subscription_count=17)
    config = generate(pgc, version, **options)
    assert int(config["max_logical_replication_workers"]) > 17
    assert int(config["max_replication_slots"]) > 17
    if version == "17":
        assert "max_active_replication_origins" not in config
    else:
        assert int(config["max_active_replication_origins"]) > 17
    with pytest.raises(ValueError, match="logical_subscription_count"):
        generate(pgc, version, replication_mode="logical", logical_subscription_count=100)


def test_timeout_respects_outage(pgc):
    options = dict(replica_outage_tolerance=172800, peak_wal_rate="32Ki")
    config = generate(pgc, **options)
    assert int(config["idle_replication_slot_timeout"].removesuffix("s")) > 172800
    assert generate(pgc, replication_mode="none")["idle_replication_slot_timeout"] == "0"


@pytest.mark.parametrize(
    "options",
    [
        {"maintenance_mem_part": 0.000002},
        {"shared_buffers_part": 0.0000005},
        {"client_mem_part": 0.000001},
    ],
)
def test_impossible_budgets_are_refused(pgc, options):
    with pytest.raises(ValueError, match="mem|buffers"):
        generate(pgc, **options)


def test_small_valid_memory_budgets(pgc):
    config = generate(pgc, shared_buffers_part=0.00005)
    assert config["vacuum_buffer_usage_limit"] == "128kB"
    pgc.make_conf("12", "2Gi", pg_version="19")
    calc = pgc.last_calculation
    assert calc["client_memory_envelope_bytes"] <= calc["available_ram_bytes"] * 0.2


def test_results_are_bound_to_their_calculation(pgc):
    first = generate(pgc, "18")
    original = pgc.build_artifact(first)
    second = generate(pgc)
    assert pgc.build_artifact(first)["artifact_hash"] == original["artifact_hash"]
    assert pgc.build_artifact(second)["inputs"]["pg_version"] == "19"
    first["shared_buffers"] = "1GB"
    assert original["postgresql_conf"]["shared_buffers"] != "1GB"
    with pytest.raises(ValueError):
        pgc.build_artifact(first)


def test_bundled_rules_are_never_mutated(pgc):
    before = copy.deepcopy(common_alg_set)
    generate(pgc)
    assert common_alg_set == before
    assert all("_source" not in rule for rules in common_alg_set.values() for rule in rules)


@pytest.mark.parametrize(
    "fields",
    [
        {"pg_version": "20"},
        {"min_conns": "wrong"},
        {"db_cpu": 0},
        {"synchronous_standby_names": False},
        {"synchronous_standby_names": 2},
    ],
)
def test_machine_errors_are_structured(fields, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(fields)))
    code = main(["--input-json=-", "--machine", "--request-id=test", "--validate-input"])
    assert code == 2
    doc = json.loads(capsys.readouterr().out)
    assert (doc["status"], doc["request_id"], doc["command"]) == (
        "failed",
        "test",
        "validate-input",
    )
    assert doc["error"]["code"] == "validation_error"


def test_failed_write_preserves_original(tmp_path, monkeypatch):
    path = tmp_path / "postgresql.conf"
    path.write_text("fsync=on\n")

    def fail(_):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr("os.fsync", fail)
        with pytest.raises(OSError, match="disk full"):
            _write_output("partial", path)
    assert path.read_text() == "fsync=on\n"
    assert list(tmp_path.iterdir()) == [path]
    path.chmod(0o640)
    _write_output("new", path)
    assert path.read_text() == "new"
    assert path.stat().st_mode & 0o777 == 0o640
    assert next(tmp_path.glob("*.bak")).read_text() == "fsync=on\n"


def test_wal_uses_final_profile(pgc):
    options = dict(conf_profiles="profile_1c", duty_db="financial", peak_wal_rate="4Mi")
    config = generate(pgc, **options)
    assert config["checkpoint_timeout"] == "15min"
    assert config["max_wal_size"] == "7200MB"
    assert pgc.last_calculation["checkpoint_timeout_seconds"] == 900
    assert pgc.last_calculation["autovacuum_naptime"] == config["autovacuum_naptime"]
    assert generate(pgc, wal_disk_budget="8Gi", **options)["max_wal_size"] == "4096MB"
    assert "max_wal_size_capped_by_wal_budget" in {a["code"] for a in pgc.last_advisories}


def test_downgrade_history(pgc):
    diff = pgc.settings_history(["19", "18"]).artifact["differences"]
    assert "io_workers" in diff["New parameters"]
    assert "io_max_workers" in diff["Deprecated parameters"]


def test_all_profile_replacements_are_recorded(pgc):
    generate(pgc, conf_profiles="ext_perf,profile_backend_perf")
    changes = [r for r in pgc.last_overrides if r["parameter"] == "autovacuum_naptime"]
    assert [(r["from"], r["to"]) for r in changes] == [
        ("base", "ext_perf"),
        ("ext_perf", "profile_backend_perf"),
    ]
    assert pgc.last_calculation["autovacuum_vacuum_scale_factor"] == 0.01


@pytest.mark.parametrize(
    "flag,command",
    [
        ("--version", "version"),
        ("--settings-history=19,18", "settings-history"),
        ("--specific-setting-history=io_workers", "specific-setting-history"),
        ("--validate-input", "validate-input"),
        ("--component-capabilities", "capabilities"),
    ],
)
def test_machine_stdout_is_an_envelope_even_with_out(flag, command, capsys, tmp_path):
    target = tmp_path / "response.json"
    assert (
        main(
            [
                "--machine",
                "--request-id",
                "r",
                "--db-cpu=8",
                "--db-ram=16Gi",
                flag,
                f"--out={target}",
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert target.read_text() == output
    response = json.loads(output)
    assert (response["command"], response["request_id"], response["status"]) == (
        command,
        "r",
        "succeeded",
    )


def test_memory_bytes_and_native_units(pgc):
    from pg_configurator.configurator import UnitConverter

    assert UnitConverter.size_to(7596, UnitConverter.sys_pg) == "7596B"
    pgc.ext_params = [
        {"name": "maintenance_work_mem", "const": "3798"},
        {"name": "autovacuum_work_mem", "const": "5064"},
    ]
    config = generate(pgc)
    assert config.build_artifact()["calculation"]["maintenance_memory_envelope_bytes"] == 31113216
    pgc.ext_params = [{"name": "vacuum_buffer_usage_limit", "const": "92kB"}]
    with pytest.raises(ValueError, match="128kB"):
        generate(pgc)


def test_external_rule_cannot_bypass_topology(pgc):
    pgc.ext_params = [{"name": "synchronous_standby_names", "const": "'ANY 7 (*)'"}]
    with pytest.raises(ValueError, match="synchronous_standby_names"):
        generate(pgc)
    pgc.ext_params = [{"name": "max_wal_senders", "const": "1"}]
    with pytest.raises(ValueError, match="max_wal_senders"):
        generate(pgc, replica_count=2, synchronous_standby_names="2 (*)")
    pgc.ext_params = [{"name": "idle_replication_slot_timeout", "const": "1d"}]
    with pytest.raises(ValueError, match="idle_replication_slot_timeout"):
        generate(pgc, replica_outage_tolerance=172800)


def test_previous_metadata_and_caller_changes_do_not_leak(pgc):
    config = generate(pgc)
    before = config.build_artifact()
    pgc.last_inputs["pg_version"] = "18"
    pgc.last_parameter_details.clear()
    before["parameters"].clear()
    after = config.build_artifact()
    assert after["inputs"]["pg_version"] == "19"
    assert after["parameters"]["shared_buffers"]["value"] == config["shared_buffers"]
    with pytest.raises(ValueError, match="make_conf"):
        pgc.build_artifact(dict(config))
