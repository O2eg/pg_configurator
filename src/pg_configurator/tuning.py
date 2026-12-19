"""Independent sizing decisions and policy data shared with the web exporter."""

import re
from dataclasses import dataclass

# Keep these patterns in the intersection of Python and ECMAScript regex syntax.
# PostgreSQL's syncrep_scanner.l tokenizes quoted identifiers before punctuation.
STANDBY_TOKEN = (
    r'[ \t\f\v]+|"(?:[^"]|"")*"|'
    r"(?:[A-Za-z_]|[^\x00-\x7f])(?:[A-Za-z_0-9$]|[^\x00-\x7f])*|[0-9]+|[*,()]|."
)
STANDBY_ERROR = (
    "Invalid synchronous_standby_names: expected a list of names "
    "or a positive count followed by (names)"
)
QUORUM_ERROR = (
    "synchronous_standby_names requires more standbys than the declared topology, "
    "candidate names or max_wal_senders allow"
)
WORKER_ERROR = (
    "logical_subscription_count leaves insufficient worker capacity for apply, "
    "synchronization and parallel workers"
)
WORKER_LIMIT = 64
# Duty-specific targets, also exported for Node and the offline browser.
WORKLOADS = {
    "financial": {
        "duty_work_mem_cap_bytes": 16 * 1024**2,
        "autovacuum_naptime": "30s",
        "autovacuum_vacuum_scale_factor": 0.02,
        "autovacuum_analyze_scale_factor": 0.01,
        "parallel_setup_cost": 2000,
        "parallel_tuple_cost": 0.15,
        "min_parallel_table_scan_size": "32MB",
        "min_parallel_index_scan_size": "2MB",
        "max_standby_streaming_delay": "30s",
        "statistics_duty_base": 500,
        "statistics_duty_cap": 1000,
        "duty_io_cap": 4,
        "lock_timeout": "5s",
        "statement_timeout": "5min",
        "idle_in_transaction_session_timeout": "5min",
        "idle_session_timeout": "4h",
        "transaction_timeout": "30min",
        "tcp_keepalives_idle_seconds": 60,
        "tcp_keepalives_interval_seconds": 10,
        "desired_tcp_keepalives_count": 6,
        "replication_network_timeout": "60s",
        "auto_explain_log_min_duration": "5s",
        "auto_explain_sample_rate": 0.01,
        "log_transaction_sample_rate": 0.0001,
        "log_statement_sample_rate": 0.001,
        "checkpoint_timeout": "5min",
    },
    "oltp": {
        "duty_work_mem_cap_bytes": 32 * 1024**2,
        "autovacuum_naptime": "20s",
        "autovacuum_vacuum_scale_factor": 0.015,
        "autovacuum_analyze_scale_factor": 0.0075,
        "parallel_setup_cost": 1500,
        "parallel_tuple_cost": 0.12,
        "min_parallel_table_scan_size": "16MB",
        "min_parallel_index_scan_size": "1MB",
        "max_standby_streaming_delay": "45s",
        "statistics_duty_base": 500,
        "statistics_duty_cap": 2500,
        "duty_io_cap": 8,
        "lock_timeout": "10s",
        "statement_timeout": "15min",
        "idle_in_transaction_session_timeout": "10min",
        "idle_session_timeout": "6h",
        "transaction_timeout": "1h",
        "tcp_keepalives_idle_seconds": 90,
        "tcp_keepalives_interval_seconds": 15,
        "desired_tcp_keepalives_count": 6,
        "replication_network_timeout": "90s",
        "auto_explain_log_min_duration": "8s",
        "auto_explain_sample_rate": 0.015,
        "log_transaction_sample_rate": 0.00025,
        "log_statement_sample_rate": 0.0025,
        "checkpoint_timeout": "10min",
    },
    "mixed": {
        "duty_work_mem_cap_bytes": 64 * 1024**2,
        "autovacuum_naptime": "30s",
        "autovacuum_vacuum_scale_factor": 0.02,
        "autovacuum_analyze_scale_factor": 0.01,
        "parallel_setup_cost": 1000,
        "parallel_tuple_cost": 0.1,
        "min_parallel_table_scan_size": "8MB",
        "min_parallel_index_scan_size": "512kB",
        "max_standby_streaming_delay": "60s",
        "statistics_duty_base": 1000,
        "statistics_duty_cap": 5000,
        "duty_io_cap": 8,
        "lock_timeout": "15s",
        "statement_timeout": "30min",
        "idle_in_transaction_session_timeout": "15min",
        "idle_session_timeout": "8h",
        "transaction_timeout": "2h",
        "tcp_keepalives_idle_seconds": 120,
        "tcp_keepalives_interval_seconds": 30,
        "desired_tcp_keepalives_count": 4,
        "replication_network_timeout": "120s",
        "auto_explain_log_min_duration": "10s",
        "auto_explain_sample_rate": 0.02,
        "log_transaction_sample_rate": 0.0005,
        "log_statement_sample_rate": 0.005,
        "checkpoint_timeout": "15min",
    },
    "statistic": {
        "duty_work_mem_cap_bytes": 256 * 1024**2,
        "autovacuum_naptime": "30s",
        "autovacuum_vacuum_scale_factor": 0.02,
        "autovacuum_analyze_scale_factor": 0.01,
        "parallel_setup_cost": 500,
        "parallel_tuple_cost": 0.05,
        "min_parallel_table_scan_size": "4MB",
        "min_parallel_index_scan_size": "256kB",
        "max_standby_streaming_delay": "5min",
        "statistics_duty_base": 2500,
        "statistics_duty_cap": 5000,
        "duty_io_cap": 16,
        "lock_timeout": "1min",
        "statement_timeout": "4h",
        "idle_in_transaction_session_timeout": "1h",
        "idle_session_timeout": "24h",
        "transaction_timeout": "8h",
        "tcp_keepalives_idle_seconds": 300,
        "tcp_keepalives_interval_seconds": 30,
        "desired_tcp_keepalives_count": 3,
        "replication_network_timeout": "300s",
        "auto_explain_log_min_duration": "30s",
        "auto_explain_sample_rate": 0.05,
        "log_transaction_sample_rate": 0.001,
        "log_statement_sample_rate": 0.01,
        "checkpoint_timeout": "30min",
    },
}


def parse_synchronous_standby_names(text, version="19"):
    """Read the three forms of syncrep_gram.y without splitting quoted names."""
    if not text:
        return None, 1, []
    tokens = [s for s in re.findall(STANDBY_TOKEN, text) if s[0] not in " \t\f\v"]
    method = None
    if len(tokens) > 1 and tokens[0].upper() in ("FIRST", "ANY"):
        method = tokens.pop(0).upper()
    count = 1
    if (
        len(tokens) >= 4
        and tokens[1] == "("
        and tokens[-1] == ")"
        and re.fullmatch("[0-9]+", tokens[0])
    ):
        digits = tokens[0].lstrip("0")
        if not digits or len(digits) > 10:
            raise ValueError(STANDBY_ERROR)
        count = int(digits)
        tokens = tokens[2:-1]
    elif method:
        raise ValueError(STANDBY_ERROR)

    if not 0 < count <= 2147483647 or len(tokens) % 2 == 0:
        raise ValueError(STANDBY_ERROR)
    names = []
    for index, token in enumerate(tokens):
        if index % 2:
            if token != ",":
                raise ValueError(STANDBY_ERROR)
        elif token.startswith('"') and len(token) > 2:
            names.append(token[1:-1].replace('""', '"'))
        elif (token == "*" or token[0].isalnum() or token[0] == "_" or ord(token[0]) >= 128) and (
            version == "9.6" or token.upper() not in ("FIRST", "ANY")
        ):
            names.append(token)
        else:
            raise ValueError(STANDBY_ERROR)
    return method, count, names


def check_quorum(required, names, replicas, subscriptions, senders):
    if not names:
        return
    available = min(replicas + subscriptions, senders)
    if "*" not in names:
        available = min(available, len({name.lower() for name in names}))
    if required > available:
        raise ValueError(QUORUM_ERROR)


@dataclass(frozen=True)
class ReplicationBudget:
    slots: int
    senders: int
    logical_workers: int
    sync_workers: int
    parallel_apply: int
    worker_processes: int


def replication_budget(enabled, logical, replicas, subscriptions, parallel, reserved, major):
    """Allow one leader per subscription and shared capacity for initial sync and apply."""
    sync = min(4, subscriptions + 1) if logical else 0
    apply = min(4, subscriptions) if major >= 16 else 0
    logical_workers = max(2, subscriptions + sync + apply) if logical else 0
    workers = max(8, parallel + logical_workers + reserved + 2)
    if workers > WORKER_LIMIT:
        raise ValueError(WORKER_ERROR)
    slots = replicas + subscriptions + max(2, sync) if enabled else 0
    senders = slots + replicas + 2 if enabled else 0
    return ReplicationBudget(slots, senders, logical_workers, sync, apply, workers)


def client_memory(per_session, temp_fraction, allocations, preferred_temp, preferred_work, cap):
    """Preserve the preferred work area first, then fit both PostgreSQL minima."""
    min_temp = 100 * 8192
    if per_session < min_temp + allocations * 64 * 1024:
        raise ValueError(
            "client_mem_part cannot fit minimum temp_buffers and work_mem per active session"
        )
    target = min(32 * 1024**2, max(preferred_temp, per_session * temp_fraction))
    temp = max(min_temp, min(target, per_session - preferred_work * allocations))
    # temp_buffers uses pages. Round down before splitting the remaining bytes.
    temp = int(temp // 8192) * 8192
    return min((per_session - temp) / allocations, cap), temp


def duration_seconds(value, default_unit="s"):
    """Read an integer GUC duration, including a bare value in native units."""
    units = {"us": 1e-6, "ms": 0.001, "s": 1, "min": 60, "h": 3600, "d": 86400}
    match = re.fullmatch(r"([0-9]+)(us|ms|s|min|h|d)?", str(value).strip("'"))
    if not match:
        raise ValueError(f"Invalid PostgreSQL duration: {value}")
    return int(match[1]) * units[match[2] or default_unit]
