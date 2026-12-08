"""
Starlink Dish Monitoring Dashboard
Connects to the dish gRPC API at 192.168.100.1:9200 (standard gRPC/HTTP2).
Requires: pip install grpcio grpcio-tools grpcio-reflection pyserial
"""

import os
import sys
import csv
import math
import time
import datetime
import threading
import subprocess
import tempfile
import struct
import tkinter as tk
from tkinter import ttk, font as tkfont
from collections import deque
from pathlib import Path

DISH_HOST = "192.168.100.1:9200"

# Firmware the proto below was transcribed from (the dish's own gRPC SERVER
# REFLECTION on a Starlink Mini, hardware mini1_pez_proto1). Field numbers are exact
# for this build.
#
# The version string is now only a FALLBACK. On every (re)connect the dashboard asks
# the dish for its live schema by reflection and checks each field it reads - number,
# name, type - against PROTO_SRC (see verify_schema). A firmware bump that moves
# nothing shows "verified live"; one that moves a field names it. Only when
# reflection is unavailable does the panel fall back to comparing this string.
KNOWN_FIRMWARE = "2026.11.18.mr91617.1"

POLL_INTERVAL = 2    # seconds between live polls
HISTORY_LEN  = 600   # sparkline sample buffer; 600 pts × 2 s = 20 min
HIST_POINTS  = 600   # throughput history deque; 600 pts × 2 s = 20 min
BOXCAR_N     = 100   # throughput mean = moving boxcar over the last 100 samples

# Slower side requests, each on its own clock inside the poll loop. A request the
# dish refuses (PERMISSION_DENIED / UNIMPLEMENTED) is not asked again until the
# next reconnect.
HISTORY_EVERY = 10   # s: get_history -> power draw + outage list
MAP_EVERY     = 60   # s: dish_get_obstruction_map (~60 KB)
DIAG_EVERY    = 60   # s: get_diagnostics -> hardware self-test

# Outage timestamps in get_history are GPS-epoch nanoseconds (the event log beside
# them is Unix time; the two differ by exactly the leap-second count). Verified live:
# the same boot outage reads 18.000 s apart in the two clocks.
GPS_EPOCH_UNIX = 315964800   # 1980-01-06T00:00:00Z
GPS_LEAP_S     = 18          # GPS - UTC since 2017-01-01

GPS_PORT = "COM10"
GPS_BAUD = 9600

# Optional "Likely satellite" TLE matching (detail window). Requires sgp4 + numpy.
# Starlink schedules beams on a fixed 15 s grid: a dish re-selects the best
# satellite at each boundary and holds that choice for the whole window. The grid
# is phase-locked to :12, :27, :42 and :57 past every minute (12 s offset, 15 s
# step). The estimator therefore re-evaluates once per window on that same phase -
# not on a free-running timer - and reports where we are in the current lock window.
HANDOFF_PERIOD = 15   # s the dish holds a satellite before it may re-select
HANDOFF_OFFSET = 12   # s past the minute the 15 s grid is anchored to

# ---------------------------------------------------------------------------
# Frozen-build awareness (PyInstaller .exe)
# ---------------------------------------------------------------------------
# When run as a bundled .exe two assumptions from the source layout break:
#   1. there is no Python interpreter to invoke `-m grpc_tools.protoc`, and
#   2. __file__ points inside a temp extraction dir that is wiped on exit.
# So writable files (logs, caches, saved settings) anchor to the folder holding
# the .exe, and the protobuf is pre-compiled at build time and bundled instead
# of compiled on first run. In source mode both bases are the script's folder,
# so nothing about the normal `python starlink_dashboard.py` path changes.
FROZEN = getattr(sys, "frozen", False)

def _writable_base():
    """Folder for files the app creates at runtime. Next to the .exe when frozen."""
    return Path(sys.executable).parent if FROZEN else Path(__file__).parent

def _bundle_base():
    """Folder holding read-only resources baked into the build (the compiled
    protobuf modules). PyInstaller extracts them under sys._MEIPASS."""
    if FROZEN:
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).parent

APP_DIR = _writable_base()

# ---------------------------------------------------------------------------
# Proto generation (embedded .proto, compiled at first run)
# ---------------------------------------------------------------------------

PROTO_DIR = Path(tempfile.gettempdir()) / "starlink_proto"
PROTO_FILE = PROTO_DIR / "starlink.proto"

PROTO_SRC = r"""
syntax = "proto3";
package SpaceX.API.Device;

service Device {
    rpc Handle(Request) returns (Response) {}
}

// ---------------------------------------------------------------------------
// Transcribed from the dish's own gRPC SERVER REFLECTION on firmware
// 2026.11.18.mr91617.1 (Starlink Mini, hardware mini1_pez_proto1) - the
// authoritative schema. Only the subset the app reads is here. Field names and
// numbers match the dish exactly, so verify_schema() can check them live.
// Enum TYPE names are local (the dish spreads some across other packages); only
// value names/numbers matter on the wire, and those match.
// ---------------------------------------------------------------------------

message DeviceInfo {
    string id = 1;
    string hardware_version = 2;
    string software_version = 3;
    string country_code = 4;
    int32  utc_offset_s = 5;
    bool   software_partitions_equal = 6;
    int32  bootcount = 8;
}

message DeviceState {
    uint64 uptime_s = 1;
}

enum AttitudeEstimationState {
    FILTER_RESET = 0;
    FILTER_UNCONVERGED = 1;
    FILTER_CONVERGED = 2;
    FILTER_FAULTED = 3;
    FILTER_INVALID = 4;
}

enum HasActuators {
    HAS_ACTUATORS_UNKNOWN = 0;
    HAS_ACTUATORS_YES = 1;
    HAS_ACTUATORS_NO = 2;      // fixed panel (Mini, Standard): beam steers electronically
}

enum SoftwareUpdateState {
    SOFTWARE_UPDATE_STATE_UNKNOWN = 0;
    IDLE = 1;
    FETCHING = 2;
    PRE_CHECK = 3;
    WRITING = 4;
    POST_CHECK = 5;
    REBOOT_REQUIRED = 6;
    DISABLED = 7;
    FAULTED = 8;
}

enum UserMobilityClass {
    STATIONARY = 0;
    NOMADIC = 1;
    MOBILE = 2;
}

enum UserClassOfService {
    UNKNOWN_USER_CLASS_OF_SERVICE = 0;
    CONSUMER = 1;
    BUSINESS = 2;
    BUSINESS_PLUS = 3;
    COMMERCIAL_AVIATION = 4;
}

enum UtDisablementCode {      // dish package: SpaceX.API.Satellites.Network
    UNKNOWN_STATE = 0;
    OKAY = 1;
    NO_ACTIVE_ACCOUNT = 2;
    TOO_FAR_FROM_SERVICE_ADDRESS = 3;
    IN_OCEAN = 4;
    BLOCKED_COUNTRY = 6;
    DATA_OVERAGE_SANDBOX_POLICY = 7;
    CELL_IS_DISABLED = 8;
    ROAM_RESTRICTED = 10;
    UNKNOWN_LOCATION = 11;
    ACCOUNT_DISABLED = 12;
    UNSUPPORTED_VERSION = 13;
    MOVING_TOO_FAST_FOR_POLICY = 14;
    UNDER_AVIATION_FLYOVER_LIMITS = 15;
    BLOCKED_AREA = 16;
    OUTSIDE_HOME_REGION = 17;
}

enum RateLimitReason {        // dish package: SpaceX.API.Telemetron.Public.Integrations
    UNKNOWN = 0;
    NO_LIMIT = 1;
    POLICY_LIMIT = 2;
    USER_CUSTOM_LIMIT = 3;
    OVERAGE_LIMIT = 5;
    LOW_SPEED_POLICY_LIMIT = 6;
}

enum ObstructionMapReferenceFrame {
    FRAME_UNKNOWN = 0;
    FRAME_EARTH = 1;
    FRAME_UT = 2;             // the dish's own frame: center = panel normal
}

// Obstruction stats (status field 1004). fraction_obstructed is the 0-1 fraction.
message DishObstructionStats {
    float  fraction_obstructed = 1;
    float  valid_s = 4;
    bool   currently_obstructed = 5;
    float  avg_prolonged_obstruction_duration_s = 6;
    float  avg_prolonged_obstruction_interval_s = 7;
    bool   avg_prolonged_obstruction_valid = 8;
    float  time_obstructed = 9;
    uint32 patches_valid = 10;
    bool   map_valid = 11;
}

// Active alerts (status field 1005). Every flag the dish defines on this build.
message DishAlerts {
    bool motors_stuck = 1;
    bool thermal_shutdown = 2;
    bool thermal_throttle = 3;
    bool unexpected_location = 4;
    bool mast_not_near_vertical = 5;
    bool slow_ethernet_speeds = 6;
    bool install_pending = 8;
    bool is_heating = 9;
    bool power_supply_thermal_throttle = 10;
    bool is_power_save_idle = 11;
    bool dbf_telem_stale = 14;
    bool low_motor_current = 16;
    bool lower_signal_than_predicted = 17;
    bool slow_ethernet_speeds_100 = 18;
    bool obstruction_map_reset = 19;
    bool dish_water_detected = 20;
    bool router_water_detected = 21;
    bool upsu_router_port_slow = 22;
    bool no_ethernet_link = 23;
}

// An outage: the current one (status 1014, absent when the link is up) and the
// list in get_history. start_timestamp_ns is GPS-epoch nanoseconds.
message DishOutage {
    enum Cause {
        UNKNOWN = 0;
        BOOTING = 1;
        STOWED = 2;
        THERMAL_SHUTDOWN = 3;
        NO_SCHEDULE = 4;
        NO_SATS = 5;
        OBSTRUCTED = 6;
        NO_DOWNLINK = 7;
        NO_PINGS = 8;
        ACTUATOR_ACTIVITY = 9;
        CABLE_TEST = 10;
        SLEEPING = 11;
        SKY_SEARCH = 13;
        INHIBIT_RF = 14;
    }
    Cause  cause = 1;
    int64  start_timestamp_ns = 2;
    uint64 duration_ns = 3;
    bool   did_switch = 4;
}

// GPS fix status (status field 1015). Position itself needs get_location, which
// this dish refuses ("Disabled due to policy").
message DishGpsStats {
    bool   gps_valid = 1;
    uint32 gps_sats = 2;
    bool   no_sats_after_ttff = 3;
    bool   inhibit_gps = 4;
    AttitudeEstimationState pnt_filter_convergence_state = 5;
}

// Subsystem bring-up flags (status field 1019). Undocumented. On the Mini, cady
// stays false while the link is up, so false is not by itself a fault.
message DishReadyStates {
    bool cady = 1;
    bool scp  = 2;
    bool l1l2 = 3;
    bool xphy = 4;
    bool aap  = 5;
    bool rf   = 6;
}

message SoftwareUpdateStats {
    SoftwareUpdateState software_update_state = 1;
    float software_update_progress = 2;      // 0-1
    bool  update_requires_reboot = 3;
    int64 reboot_scheduled_utc_time = 4;
}

// Pointing (status field 1027). tilt_angle_deg is the panel's tilt from vertical,
// measured by the dish. boresight_* = where the panel FACES (on a fixed panel
// that is not where the beam points). desired_* = where the dish would like to face.
message AlignmentStats {
    HasActuators has_actuators = 1;
    float tilt_angle_deg = 3;
    float boresight_azimuth_deg = 4;
    float boresight_elevation_deg = 5;
    AttitudeEstimationState attitude_estimation_state = 6;
    float attitude_uncertainty_deg = 7;
    float desired_boresight_azimuth_deg = 8;
    float desired_boresight_elevation_deg = 9;
}

// Dish settings (status field 2000; also dish_get_config). Read-only here.
message DishConfig {
    enum SnowMeltMode {
        AUTO = 0;
        ALWAYS_ON = 1;
        ALWAYS_OFF = 2;
    }
    SnowMeltMode snow_melt_mode = 1;
    uint32 power_save_start_minutes = 4;
    uint32 power_save_duration_minutes = 5;
    bool   power_save_mode = 6;
    bool   swupdate_three_day_deferral_enabled = 7;
    uint32 swupdate_reboot_hour = 9;
    bool   loss_of_ext_power_auto_off_enabled = 10;
    bool   no_burst_auto_off_enabled = 11;
    uint32 loss_of_ext_power_auto_off_timeout_seconds = 12;
    uint32 no_burst_auto_off_timeout_seconds = 13;
}

message DishBatteryStats {
    uint32 state_of_charge = 1;
    bool   is_charging = 2;
    bool   battery_attached = 4;
    float  power_w = 5;
    uint32 time_to_charge_minutes = 6;
    uint32 time_to_empty_minutes = 7;
    float  temperature_c = 8;
}

message DishUsbcStats {
    float power_w = 1;
    float max_power_w = 2;
    bool  source_detected = 3;
    bool  sink_detected = 4;
}

message PowerSourceStats {
    enum PowerSource {        // dish: Telemetron...UserPowerSource.AutoEnum
        unknown = 0;
        usbc = 1;
        battery = 2;
        usbc_and_battery = 3;
    }
    DishBatteryStats battery_stats = 2;
    DishUsbcStats    usbc_stats = 3;
    PowerSource      power_source = 4;
}

// Authoritative field numbers (dish gRPC reflection, fw 2026.11.18.mr91617.1).
message DishGetStatusResponse {
    DeviceInfo  device_info  = 1;
    DeviceState device_state = 2;

    float pop_ping_drop_rate      = 1003;
    DishObstructionStats obstruction_stats = 1004;
    DishAlerts  alerts            = 1005;
    float downlink_throughput_bps = 1007;
    float uplink_throughput_bps   = 1008;
    float pop_ping_latency_ms     = 1009;
    bool  stow_requested          = 1010;

    // Where the panel faces. Azimuth comes back in -180..180 (e.g. -58 = 302 deg).
    float boresight_azimuth_deg   = 1011;
    float boresight_elevation_deg = 1012;

    DishOutage   outage           = 1014;   // present only during an outage
    DishGpsStats gps_stats        = 1015;
    int32 eth_speed_mbps          = 1016;
    UserMobilityClass mobility_class = 1017;
    bool  is_snr_above_noise_floor = 1018;  // numeric SNR is gone; see signal_quality
    DishReadyStates ready_states  = 1019;
    UserClassOfService class_of_service = 1020;
    SoftwareUpdateState software_update_state = 1021;
    bool  is_snr_persistently_low = 1022;
    HasActuators has_actuators    = 1023;
    UtDisablementCode disablement_code = 1024;
    SoftwareUpdateStats software_update_stats = 1026;
    AlignmentStats alignment_stats = 1027;
    bool  is_cell_disabled        = 1029;
    bool  swupdate_reboot_ready   = 1030;
    int32 seconds_until_swupdate_reboot_possible = 1031;
    repeated string connected_routers = 1040;
    bool  is_moving_fast_persisted = 1042;
    RateLimitReason dl_bandwidth_restricted_reason = 1044;
    RateLimitReason ul_bandwidth_restricted_reason = 1045;
    bool  treat_as_metered        = 1056;
    float signal_quality          = 1057;   // 0-1; new numeric signal metric
    PowerSourceStats power_source_stats = 1059;
    DishConfig config             = 2000;
}

message DishGetHistoryResponse {
    // Ring buffers, 1 Hz: sample k lives at index k % len. `current` counts every
    // sample written since boot; ring_ordered() turns a buffer into oldest->newest.
    uint64 current = 1;
    repeated float pop_ping_drop_rate      = 1001;
    repeated float pop_ping_latency_ms     = 1002;
    repeated float downlink_throughput_bps = 1003;
    repeated float uplink_throughput_bps   = 1004;
    repeated DishOutage outages            = 1009;
    repeated float power_in                = 1010;   // watts drawn by the dish
}

// Obstruction map: num_rows x num_cols cells, row-major. snr per cell: -1 = no
// data yet, 1 = clear, 0..0.9 = obstructed (lower = worse). In FRAME_UT the
// center is the panel normal and the edge is max_theta_deg off-axis.
message DishGetObstructionMapResponse {
    uint32 num_rows = 1;
    uint32 num_cols = 2;
    repeated float snr = 3;
    float  max_theta_deg = 5;
    ObstructionMapReferenceFrame map_reference_frame = 6;
}

message DishGetDiagnosticsResponse {
    enum TestResult {
        NO_RESULT = 0;
        PASSED = 1;
        FAILED = 2;
    }
    enum TestResultCode {
        GENERAL = 0;
        BOOT_UP = 1;
        CPU_VOLTAGE = 2;
        DBF_AAP_CS = 3;
        DBF_NUM_FEMS = 4;
        DBF_READ_ERRORS = 5;
        DBF_T_DIE_0 = 6;
        DBF_T_DIE_1 = 7;
        DBF_T_DIE_0_VALID = 8;
        DBF_T_DIE_1_VALID = 9;
        ETH_PRIME = 10;
        EIRP = 11;
        FEM_CUT = 12;
        FUSE_AVS = 13;
        GPS = 14;
        IMU = 15;
        PHY = 16;
        SCP_ERROR = 17;
        TEMPERATURE = 18;
        VTSENS = 19;
        PERIPHERAL = 20;
    }
    TestResult hardware_self_test = 7;
    repeated TestResultCode hardware_self_test_codes = 11;
}

message GetStatusRequest {}
message GetHistoryRequest {}
message DishGetObstructionMapRequest {}
message GetDiagnosticsRequest {}

message Request {
    uint64 id = 1;
    oneof request {
        GetStatusRequest get_status = 1004;
        GetHistoryRequest get_history = 1007;
        DishGetObstructionMapRequest dish_get_obstruction_map = 2008;
        GetDiagnosticsRequest get_diagnostics = 6000;
    }
}

message Response {
    uint64 id = 1;
    oneof response {
        DishGetStatusResponse dish_get_status = 2004;
        DishGetHistoryResponse dish_get_history = 2006;
        DishGetObstructionMapResponse dish_get_obstruction_map = 2008;
        DishGetDiagnosticsResponse dish_get_diagnostics = 6001;
    }
}
"""


def ensure_proto_compiled():
    if FROZEN:
        # pb2 modules were generated at build time and bundled; no protoc needed.
        sys.path.insert(0, str(_bundle_base()))
        return
    PROTO_DIR.mkdir(exist_ok=True)
    pb2_file = PROTO_DIR / "starlink_pb2.py"
    existing = PROTO_FILE.read_text() if PROTO_FILE.exists() else ""
    needs_compile = not pb2_file.exists() or existing.strip() != PROTO_SRC.strip()
    PROTO_FILE.write_text(PROTO_SRC)
    if needs_compile:
        subprocess.check_call([
            sys.executable, "-m", "grpc_tools.protoc",
            f"--proto_path={PROTO_DIR}",
            f"--python_out={PROTO_DIR}",
            f"--grpc_python_out={PROTO_DIR}",
            str(PROTO_FILE),
        ])
    sys.path.insert(0, str(PROTO_DIR))


# ---------------------------------------------------------------------------
# Starlink client  (standard gRPC over HTTP/2)
# ---------------------------------------------------------------------------

class StarlinkClient:
    """Standard gRPC (HTTP/2) client on port 9200 — no auth required."""

    def __init__(self):
        import grpc, importlib
        ensure_proto_compiled()
        self.pb2 = importlib.import_module("starlink_pb2")
        self.pb2_grpc = importlib.import_module("starlink_pb2_grpc")
        self.channel = grpc.insecure_channel(DISH_HOST)
        self.stub = self.pb2_grpc.DeviceStub(self.channel)

    def _ask(self, name, timeout):
        req = self.pb2.Request()
        getattr(req, name).SetInParent()
        resp = self.stub.Handle(req, timeout=timeout)
        which = resp.WhichOneof("response")
        if which is None:
            raise RuntimeError(f"{name}: dish sent an empty response")
        return getattr(resp, which)

    def get_status(self):
        return self._ask("get_status", 5)

    def get_history(self):
        return self._ask("get_history", 10)

    def get_obstruction_map(self):
        return self._ask("dish_get_obstruction_map", 10)

    def get_diagnostics(self):
        return self._ask("get_diagnostics", 5)


def is_refusal(exc):
    """True for a gRPC error meaning 'this dish will not answer that request'
    (as opposed to a dropped link), so the caller can stop asking."""
    try:
        import grpc
        return exc.code() in (grpc.StatusCode.PERMISSION_DENIED,
                              grpc.StatusCode.UNIMPLEMENTED)
    except Exception:
        return False


def enum_name(msg, field):
    """Name of an enum field's current value (e.g. 'HAS_ACTUATORS_NO'), or its
    number as text if this build of the proto does not know that value."""
    fd = msg.DESCRIPTOR.fields_by_name[field]
    num = getattr(msg, field)
    v = fd.enum_type.values_by_number.get(num)
    return v.name if v is not None else str(num)


def ring_ordered(buf, current):
    """A get_history ring buffer as a list ordered oldest -> newest.

    The dish writes sample k at index k % len(buf); `current` counts every sample
    written since boot. Before the buffer has wrapped only the first `current`
    entries are real (the rest are left-over zeros)."""
    vals = list(buf)
    n = len(vals)
    if n == 0 or current <= 0:
        return []
    if current < n:
        return vals[:current]
    k = current % n
    return vals[k:] + vals[:k]


def angle_between(az1, el1, az2, el2):
    """Great-circle angle (deg) between two sky directions given as az/el."""
    a1, e1, a2, e2 = map(math.radians, (az1, el1, az2, el2))
    c = (math.sin(e1) * math.sin(e2) +
         math.cos(e1) * math.cos(e2) * math.cos(a1 - a2))
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


# ---------------------------------------------------------------------------
# Live schema check (gRPC server reflection)
# ---------------------------------------------------------------------------
# The dish answers grpc.reflection, so instead of trusting a firmware string the
# app asks the dish for its schema on every (re)connect and checks every field it
# reads: same number, same name, same wire type, same repeated-ness - walking from
# Request/Response down through each message the app uses. A firmware bump that
# moves nothing reads "verified live"; one that moves a field names it.

def fetch_dish_schema(channel, timeout=10):
    """DescriptorPool holding the dish's own definitions of the Device service and
    every file it depends on, fetched by reflection. Raises if unavailable."""
    from google.protobuf import descriptor_pb2, descriptor_pool
    from grpc_reflection.v1alpha import reflection_pb2, reflection_pb2_grpc
    stub = reflection_pb2_grpc.ServerReflectionStub(channel)
    files = {}

    def ask(**kw):
        req = reflection_pb2.ServerReflectionRequest(**kw)
        call = stub.ServerReflectionInfo(iter([req]), timeout=timeout)
        try:
            resp = next(call)
        finally:
            call.cancel()        # one answer per stream; never leave one open
        if resp.HasField("error_response"):
            raise RuntimeError(resp.error_response.error_message)
        for raw in resp.file_descriptor_response.file_descriptor_proto:
            fdp = descriptor_pb2.FileDescriptorProto.FromString(raw)
            files.setdefault(fdp.name, fdp)

    ask(file_containing_symbol="SpaceX.API.Device.Device")
    tried = set()
    while True:
        missing = {d for f in list(files.values()) for d in f.dependency if d not in files}
        if not missing:
            break
        if missing <= tried:
            raise RuntimeError(f"dish did not return {sorted(missing)[0]}")
        for d in missing - tried:
            tried.add(d)
            ask(file_by_filename=d)

    pool = descriptor_pool.DescriptorPool()
    added = set()

    def add(name):
        if name in added:
            return
        added.add(name)
        for dep in files[name].dependency:
            add(dep)
        pool.Add(files[name])

    for name in files:
        add(name)
    return pool


def compare_schema(ours, dish):
    """Walk `ours` (a message descriptor from PROTO_SRC) against the dish's message
    in the same position. Returns (fields_checked, [problem, ...])."""
    from google.protobuf.descriptor import FieldDescriptor as FD
    varint32 = {FD.TYPE_INT32, FD.TYPE_ENUM}   # enum <-> int32 decode the same

    def kind(f):
        return "int32/enum" if f.type in varint32 else f.type

    def repeated(f):
        return f.is_repeated if hasattr(f, "is_repeated") else f.label == FD.LABEL_REPEATED

    checked, problems, seen = 0, [], set()

    def walk(o, d, path):
        nonlocal checked
        if (o.full_name, d.full_name) in seen:
            return
        seen.add((o.full_name, d.full_name))
        for f in o.fields:
            where = f"{path}.{f.name}"
            df = d.fields_by_number.get(f.number)
            if df is None:
                problems.append(f"{where} (#{f.number}) no longer exists")
                continue
            if df.name != f.name:
                problems.append(f"{where} (#{f.number}) is now '{df.name}'")
                continue
            if kind(f) != kind(df) or repeated(f) != repeated(df):
                problems.append(f"{where} (#{f.number}) changed type")
                continue
            checked += 1
            if f.type == FD.TYPE_MESSAGE:
                walk(f.message_type, df.message_type, where)
            elif f.type == FD.TYPE_ENUM and df.type == FD.TYPE_ENUM:
                for v in f.enum_type.values:
                    dv = df.enum_type.values_by_name.get(v.name)
                    if dv is not None and dv.number != v.number:
                        problems.append(f"{where}: {v.name} is now {dv.number}")

    walk(ours, dish, ours.name)
    return checked, problems


def verify_schema(client):
    """('ok', n_fields) | ('bad', [problems]) | ('na', reason)."""
    try:
        import grpc_reflection  # noqa: F401  (grpcio-reflection package)
    except ImportError:
        return ("na", "grpcio-reflection not installed")
    try:
        pool = fetch_dish_schema(client.channel)
    except Exception as e:
        return ("na", f"reflection failed: {str(e)[:60]}")
    total, problems = 0, []
    for root in ("Request", "Response"):
        ours = client.pb2.DESCRIPTOR.message_types_by_name[root]
        dish = pool.FindMessageTypeByName("SpaceX.API.Device." + root)
        n, p = compare_schema(ours, dish)
        total += n
        problems += p
    return ("bad", problems) if problems else ("ok", total)


# ---------------------------------------------------------------------------
# Color palette + font scale
# ---------------------------------------------------------------------------

BG = "#0d1117"
CARD = "#161b22"
BORDER = "#30363d"
TEXT = "#e6edf3"
DIM = "#8b949e"
GREEN = "#3fb950"
YELLOW = "#d29922"
RED = "#f85149"
BLUE = "#58a6ff"
TEAL = "#39d353"
ORANGE = "#db6d28"
PURPLE = "#bc8cff"

# ---------------------------------------------------------------------------
# Fonts — named tkfont.Font objects so they can be rescaled live with the window.
# Until init_fonts() runs (needs a Tk root) these are plain tuples, which are
# still valid anywhere a font is accepted; init_fonts() swaps in Font objects and
# attach_font_scaling() resizes them on <Configure>. Updating one Font object
# restyles every widget that uses it, so the whole UI scales together.
# ---------------------------------------------------------------------------
_FONT_SPECS = {              # name: (family, base_size, weight)
    "F_CARD":       ("Consolas", 12, "bold"),    # card title
    "F_KEY":        ("Consolas", 11, "normal"),  # row key labels (dim)
    "F_VAL":        ("Consolas", 12, "normal"),  # row value text
    "F_SMALL":      ("Consolas", 10, "normal"),  # secondary labels
    "F_TINY":       ("Consolas",  8, "normal"),  # axis tick labels
    "F_BIG":        ("Consolas", 28, "bold"),    # metric card main number
    "F_SMALL_BOLD": ("Consolas", 10, "bold"),    # emphasized secondary labels
    "F_TITLE":      ("Consolas", 14, "bold"),    # window header banners
}
_FONT_OBJS = {}   # name -> tkfont.Font (populated by init_fonts)
_FONT_BASE = {}   # name -> base point size

# Tuple placeholders so references resolve before init_fonts() swaps in Font objects.
F_CARD       = _FONT_SPECS["F_CARD"]
F_KEY        = _FONT_SPECS["F_KEY"]
F_VAL        = _FONT_SPECS["F_VAL"]
F_SMALL      = _FONT_SPECS["F_SMALL"]
F_TINY       = _FONT_SPECS["F_TINY"]
F_BIG        = _FONT_SPECS["F_BIG"]
F_SMALL_BOLD = _FONT_SPECS["F_SMALL_BOLD"]
F_TITLE      = _FONT_SPECS["F_TITLE"]


def init_fonts(root):
    """Create the named Font objects once a Tk root exists, replacing the
    tuple placeholders in module globals."""
    g = globals()
    for name, (family, size, weight) in _FONT_SPECS.items():
        f = tkfont.Font(root=root, family=family, size=size, weight=weight)
        _FONT_OBJS[name] = f
        _FONT_BASE[name] = size
        g[name] = f


class FontScaler:
    """Maps window size to a clamped scale factor and resizes all named fonts."""
    def __init__(self, lo=0.80, hi=1.55):
        self.lo, self.hi = lo, hi
        self._last = None

    def apply(self, w, h, base_w, base_h):
        if w <= 1 or h <= 1:
            return
        scale = max(self.lo, min(self.hi, min(w / base_w, h / base_h)))
        q = round(scale, 2)
        if q == self._last:
            return
        self._last = q
        for name, f in _FONT_OBJS.items():
            f.configure(size=max(6, int(round(_FONT_BASE[name] * q))))


def attach_font_scaling(window, scaler, base_w, base_h):
    """Rescale fonts (debounced) whenever this top-level window is resized."""
    state = {"job": None}

    def _on_configure(e):
        if e.widget is not window:
            return            # ignore child-widget configure events
        if state["job"] is not None:
            window.after_cancel(state["job"])
        state["job"] = window.after(
            60, lambda: scaler.apply(window.winfo_width(),
                                     window.winfo_height(), base_w, base_h))

    window.bind("<Configure>", _on_configure, add="+")


def copyable_label(parent, var, fg=TEXT, font=None, bg=CARD,
                   justify="left", width=0):
    """Read-only Entry styled as a plain label.
    Supports native text selection and Ctrl+C."""
    e = tk.Entry(
        parent,
        textvariable=var,
        fg=fg,
        readonlybackground=bg,
        font=font or F_VAL,
        relief="flat", bd=0,
        highlightthickness=0,
        state="readonly",
        cursor="xterm",
        justify=justify,
    )
    if width:
        e.config(width=width)
    return e


# ---------------------------------------------------------------------------
# Canvas sparkline widget
# ---------------------------------------------------------------------------

def _nice_ticks(lo, hi, n=3):
    """Return n evenly-spaced round tick values covering [lo, hi]."""
    span = hi - lo or 1
    raw_step = span / n
    mag = 10 ** math.floor(math.log10(raw_step)) if raw_step > 0 else 1
    for mult in (1, 2, 2.5, 5, 10):
        step = mag * mult
        if span / step <= n + 1:
            break
    start = math.ceil(lo / step) * step if step else lo
    ticks = []
    v = start
    while v <= hi + step * 0.01:
        ticks.append(v)
        v += step
    return ticks


class Sparkline(tk.Canvas):
    def __init__(self, parent, maxlen=HISTORY_LEN, color=BLUE, height=56,
                 unit="", fmt="{:.1f}", y_init=None, **kw):
        super().__init__(parent, height=height, bg=CARD, highlightthickness=0, **kw)
        self.color = color
        self.unit = unit
        self.fmt = fmt
        self.y_init = y_init   # (lo, hi) preset range; used until buffer is full
        self.data: deque = deque(maxlen=maxlen)
        self.bind("<Configure>", lambda _: self._draw())

    def push(self, value):
        self.data.append(value)
        self._draw()

    def _draw(self):
        self.delete("all")
        w = self.winfo_width()
        h = self.winfo_height()
        if w < 2 or len(self.data) < 2:
            return
        vals = list(self.data)
        # Use preset range until the buffer fills, then auto-scale
        if self.y_init and len(self.data) < self.data.maxlen:
            lo, hi = self.y_init
        else:
            lo, hi = min(vals), max(vals)
            # Enforce a minimum visible range so a stable signal (e.g. SNR ≈ 19.2 dB)
            # doesn't appear as a frozen flat line.
            min_span = max(abs((lo + hi) / 2) * 0.10, 1.0)
            if hi - lo < min_span:
                mid = (lo + hi) / 2
                lo, hi = mid - min_span / 2, mid + min_span / 2
        ticks = _nice_ticks(lo, hi, n=2)

        LMARGIN = 42
        BOTTOM = 14   # room for X-axis labels
        TOP = 4
        plot_w = w - LMARGIN - 4
        plot_h = h - TOP - BOTTOM

        def to_y(v):
            return (h - BOTTOM) - (v - lo) / (hi - lo) * plot_h

        def to_x(i, n):
            return LMARGIN + i * plot_w / max(n - 1, 1)

        # Y gridlines + labels
        for tick in ticks:
            y = to_y(tick)
            self.create_line(LMARGIN, y, w - 4, y, fill=BORDER, dash=(2, 4))
            self.create_text(LMARGIN - 4, y, text=self.fmt.format(tick),
                             fill=DIM, font=F_TINY, anchor="e")

        # Axes
        self.create_line(LMARGIN, TOP, LMARGIN, h - BOTTOM, fill=BORDER)
        self.create_line(LMARGIN, h - BOTTOM, w - 4, h - BOTTOM, fill=BORDER)

        # X-axis time labels: show age of leftmost point and midpoint
        n_pts = len(vals)
        total_s = n_pts * POLL_INTERVAL
        for frac, anchor in ((0.0, "w"), (0.5, "center"), (1.0, "e")):
            age_s = total_s * (1.0 - frac)
            if age_s < 60:
                label = f"-{int(age_s)}s" if age_s > 0 else "now"
            else:
                label = f"-{int(age_s/60)}m" if age_s > 0 else "now"
            x = LMARGIN + frac * plot_w
            self.create_text(x, h - BOTTOM + 3, text=label, fill=DIM,
                             font=F_TINY, anchor="n")

        # Data line
        xs = [to_x(i, n_pts) for i in range(n_pts)]
        ys = [to_y(v) for v in vals]
        pts = []
        for x, y in zip(xs, ys):
            pts += [x, y]
        self.create_line(*pts, fill=self.color, width=2, smooth=True)


# ---------------------------------------------------------------------------
# Reusable card widgets
# ---------------------------------------------------------------------------

def make_card(parent, title, colspan=1, rowspan=1):
    frame = tk.Frame(parent, bg=CARD, bd=0, highlightthickness=1,
                     highlightbackground=BORDER)
    lbl = tk.Label(frame, text=title.upper(), bg=CARD, fg=TEXT,
                   font=F_CARD, anchor="w", padx=8, pady=6)
    lbl.pack(fill="x")
    return frame


class MetricCard:
    """Big number + unit + optional color threshold + sparkline."""
    def __init__(self, parent, title, unit="", fmt="{:.1f}",
                 low_good=False, warn=None, crit=None, spark_color=BLUE,
                 spark_y_init=None):
        self.frame = make_card(parent, title)
        self.unit = unit
        self.fmt = fmt
        self.low_good = low_good
        self.warn = warn
        self.crit = crit

        self.val_var = tk.StringVar(value="--")
        self.val_lbl = tk.Label(self.frame, textvariable=self.val_var,
                                bg=CARD, fg=TEXT, font=F_BIG, anchor="center")
        self.val_lbl.pack(fill="x", padx=8)
        # click-to-copy on the big number
        def _copy_metric(_, v=self.val_var, w=self.val_lbl):
            w.clipboard_clear(); w.clipboard_append(v.get())
            orig = w.cget("fg"); w.config(fg=DIM)
            w.after(200, lambda: w.config(fg=orig))
        self.val_lbl.bind("<Button-1>", _copy_metric)
        self.val_lbl.config(cursor="hand2")

        self.unit_lbl = tk.Label(self.frame, text=unit, bg=CARD, fg=TEXT,
                                 font=F_VAL, anchor="center")
        self.unit_lbl.pack(fill="x")

        self.spark = Sparkline(self.frame, color=spark_color, height=56,
                               unit=unit, fmt=fmt, y_init=spark_y_init)
        self.spark.pack(fill="x", padx=4, pady=4)

    def update(self, value):
        if value is None:
            self.val_var.set("--")
            return
        self.val_var.set(self.fmt.format(value))
        self.spark.push(value)

        color = GREEN
        if self.crit is not None:
            if self.low_good:
                if value >= self.crit:
                    color = RED
                elif value >= self.warn:
                    color = YELLOW
            else:
                if value <= self.crit:
                    color = RED
                elif self.warn is not None and value <= self.warn:
                    color = YELLOW
        self.val_lbl.configure(fg=color)


class StatusPanel:
    """Shows dish status flags and pointing info derived from confirmed fields."""
    def __init__(self, parent):
        self.frame = make_card(parent, "Status")
        self.rows = {}
        for key in ["Obstructed", "Obstruction", "Signal", "Alerts", "Boresight",
                    "Pointing", "Power", "GPS Fix", "Ethernet", "Uptime", "Firmware"]:
            row = tk.Frame(self.frame, bg=CARD)
            row.pack(fill="x", padx=8, pady=1)
            tk.Label(row, text=f"{key}:", bg=CARD, fg=DIM,
                     font=F_KEY, width=13, anchor="w").pack(side="left")
            var = tk.StringVar(value="--")
            e = copyable_label(row, var)
            e.pack(side="left", fill="x", expand=True)
            self.rows[key] = (var, e)

    def set(self, key, value, color=None):
        if key in self.rows:
            var, e = self.rows[key]
            var.set(str(value))
            if color:
                e.configure(fg=color)


class InfoPanel:
    def __init__(self, parent):
        self.frame = make_card(parent, "Dish Info")
        self.rows = {}
        self._entries = {}
        self._schema = None   # verify_schema() result for the current connection
        for key in ["ID", "Hardware", "Firmware", "Schema", "Update", "Self-test",
                    "Uptime", "Usage", "Tilt"]:
            row = tk.Frame(self.frame, bg=CARD)
            row.pack(fill="x", padx=8, pady=0)
            tk.Label(row, text=f"{key}:", bg=CARD, fg=DIM,
                     font=F_KEY, width=10, anchor="w").pack(side="left")
            var = tk.StringVar(value="--")
            e = copyable_label(row, var)
            e.pack(side="left", fill="x", expand=True)
            self.rows[key] = var
            self._entries[key] = e
        # Firmware-mismatch alert — empty (hidden) until a mismatch is seen
        self._fw_alert_var = tk.StringVar(value="")
        tk.Label(self.frame, textvariable=self._fw_alert_var, bg=CARD, fg=YELLOW,
                 font=F_TINY, anchor="w", wraplength=250,
                 justify="left").pack(fill="x", padx=8, pady=(2, 4))

    def set(self, key, value, color=None):
        if key in self.rows:
            self.rows[key].set(str(value))
            if color:
                self._entries[key].configure(fg=color)

    def set_schema(self, result):
        """Show the live schema check (see verify_schema); None = not run yet."""
        self._schema = result
        if result is None:
            self.set("Schema", "checking…", DIM)
        elif result[0] == "ok":
            self.set("Schema", f"{result[1]} fields match dish", GREEN)
        elif result[0] == "bad":
            self.set("Schema", f"{len(result[1])} field(s) moved", ORANGE)
        else:
            self.set("Schema", f"not checked ({result[1]})", DIM)

    def set_firmware(self, version, known):
        """Set the firmware value. Its color and warning follow the live schema
        check when it ran; the KNOWN_FIRMWARE string is only the fallback."""
        self.rows["Firmware"].set(version or "--")
        sch = self._schema
        if sch and sch[0] == "ok":
            color, alert = GREEN, ""
        elif sch and sch[0] == "bad":
            probs = sch[1]
            more = f" (+{len(probs) - 2} more)" if len(probs) > 2 else ""
            color = ORANGE
            alert = ("⚠ This firmware moved fields the dashboard reads: "
                     + "; ".join(probs[:2]) + more
                     + ". Those readings may be wrong; the dashboard keeps running.")
        elif version == known:
            color, alert = GREEN, ""
        else:
            color = ORANGE
            alert = (f"⚠ Firmware differs from {known} and the live schema check "
                     "did not run. Readings may be off if field numbers changed; "
                     "the dashboard keeps running.")
        self._entries["Firmware"].configure(fg=color)
        self._fw_alert_var.set(alert)


class StatusBar:
    def __init__(self, parent):
        self.frame = tk.Frame(parent, bg="#0a0f16", height=22)
        self.frame.pack(fill="x", side="bottom")
        self.left = tk.Label(self.frame, bg="#0a0f16", fg=DIM,
                             font=F_SMALL, anchor="w", padx=8)
        self.left.pack(side="left")
        self.right = tk.Label(self.frame, bg="#0a0f16", fg=DIM,
                              font=F_SMALL, anchor="e", padx=8)
        self.right.pack(side="right")

    def update(self, ok, msg=""):
        if ok:
            self.left.configure(text=f"● Connected  {msg}", fg=GREEN)
        else:
            self.left.configure(text=f"● {msg}", fg=RED)
        self.right.configure(text=time.strftime("%H:%M:%S"))


# ---------------------------------------------------------------------------
# IP geolocation (best-effort — Starlink does not expose GPS via gRPC)
# ---------------------------------------------------------------------------

def fetch_geolocation():
    """Returns dict with lat, lon, city, region, country, isp or raises."""
    import urllib.request, json
    with urllib.request.urlopen("http://ip-api.com/json?fields=lat,lon,city,regionName,country,isp,query", timeout=6) as r:
        return json.loads(r.read())


# (SectorChart was removed in the reflection-based proto correction: it rendered
#  status field 1028, which the authoritative schema shows is
#  initialization_duration_seconds, not per-sector signal data.)


class ReadyStatesPanel:
    # (attr, acronym, plain-language description). These are the dish's internal,
    # undocumented subsystem bring-up flags; descriptions are best-effort.
    _FLAGS = [
        ("cady", "CADY",  "Modem (Cady ASIC)"),
        ("scp",  "SCP",   "System control proc."),
        ("l1l2", "L1/L2", "Link layers 1 & 2"),
        ("xphy", "XPHY",  "PHY subsystem"),
        ("aap",  "AAP",   "App / access layer"),
        ("rf",   "RF",    "RF / transceiver"),
    ]

    def __init__(self, parent):
        self.frame = make_card(parent, "Ready States")
        # Not "all green = operational": a Mini passes traffic with CADY off, so a
        # flag that is off while the link is up is shown gray, not as a fault.
        tk.Label(self.frame,
                 text="Bring-up flags (undocumented). Gray = off while the link "
                      "is up; red = off with it down.",
                 bg=CARD, fg=DIM, font=F_TINY, anchor="w",
                 wraplength=260, justify="left").pack(fill="x", padx=8, pady=(0, 4))
        self._rows = {}
        for attr, acro, desc in self._FLAGS:
            row = tk.Frame(self.frame, bg=CARD)
            row.pack(fill="x", padx=8, pady=1)
            dot = tk.Label(row, text="●", bg=CARD, fg=DIM, font=F_VAL)
            dot.pack(side="left")
            tk.Label(row, text=acro, bg=CARD, fg=TEXT, font=F_SMALL_BOLD,
                     width=6, anchor="w").pack(side="left", padx=(4, 2))
            tk.Label(row, text=desc, bg=CARD, fg=DIM, font=F_SMALL,
                     anchor="w").pack(side="left")
            status = tk.Label(row, text="--", bg=CARD, fg=DIM,
                              font=F_SMALL, anchor="e")
            status.pack(side="right")
            self._rows[attr] = (dot, status)

    def update(self, ready_states_msg, link_up=False):
        for attr, _, _ in self._FLAGS:
            ok = getattr(ready_states_msg, attr, False)
            dot, status = self._rows[attr]
            if ok:
                color, text = GREEN, "Ready"
            elif link_up:
                color, text = DIM, "Off"
            else:
                color, text = RED, "Down"
            dot.configure(fg=color)
            status.configure(text=text, fg=color)


class DetailInfoPanel:
    """Shows extended fields for the detail window."""
    KEYS = ["GPS", "Country", "Mount", "Boresight", "Desired", "Pointing",
            "Attitude ±", "Likely Sat", "Router"]

    def __init__(self, parent, title="Extended Info", keys=None, key_width=12):
        self.frame = make_card(parent, title)
        self.rows = {}
        for key in (keys or self.KEYS):
            row = tk.Frame(self.frame, bg=CARD)
            row.pack(fill="x", padx=8, pady=0)
            tk.Label(row, text=f"{key}:", bg=CARD, fg=DIM,
                     font=F_KEY, width=key_width, anchor="w").pack(side="left")
            var = tk.StringVar(value="--")
            e = copyable_label(row, var)
            e.pack(side="left", fill="x", expand=True)
            self.rows[key] = (var, e)

    def set(self, key, value, color=None):
        if key in self.rows:
            var, e = self.rows[key]
            var.set(str(value))
            e.configure(fg=color or TEXT)


class ObstructionMapPanel:
    """The dish's own obstruction map (dish_get_obstruction_map), drawn as sent.

    In FRAME_UT the map is in the dish's frame: the center is the panel normal and
    the edge is max_theta_deg off-axis. Which way the image's "up" points on the
    compass is not documented and could not yet be pinned from live data, so no
    compass is drawn - the map shows WHAT is blocked and how far off-axis, not
    which bearing. (On a boat the dish frame is the useful one anyway: the mast
    and radar stay put relative to the panel as the hull turns.)"""
    CLEAR  = "#1f4b7a"   # observed, full signal
    PART   = ORANGE      # observed, reduced signal (0.1-0.9)
    BLOCK  = RED         # observed, fully obstructed (0)
    NODATA = "#0a0f16"   # no satellite has crossed this cell yet

    def __init__(self, parent):
        self.frame = make_card(parent, "Obstruction Map")
        self.info_var = tk.StringVar(value="Waiting for the dish…")
        tk.Label(self.frame, textvariable=self.info_var, bg=CARD, fg=DIM,
                 font=F_TINY, anchor="w", justify="left",
                 wraplength=300).pack(fill="x", padx=8)
        self.canvas = tk.Canvas(self.frame, bg=self.NODATA, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, padx=6, pady=(2, 6))
        self._img = None      # n x n base image
        self._shown = None    # scaled copy on the canvas (Tk needs the ref kept)
        self._meta = None     # (rows, cols, max_theta, frame name)
        self.canvas.bind("<Configure>", lambda e: self._redraw())

    def set_unavailable(self, reason):
        self._img, self._shown, self._meta = None, None, None
        self.info_var.set(reason)
        self._redraw()

    def update(self, m):
        n_r, n_c = int(m.num_rows), int(m.num_cols)
        snr = list(m.snr)
        if n_r == 0 or n_c == 0 or len(snr) != n_r * n_c:
            self.set_unavailable("Obstruction map not ready yet")
            return
        seen = part = block = 0
        rows = []
        for r in range(n_r):
            row = []
            for v in snr[r * n_c:(r + 1) * n_c]:
                if v < 0:
                    row.append(self.NODATA)
                    continue
                seen += 1
                if v >= 1.0:
                    row.append(self.CLEAR)
                elif v > 0:
                    part += 1
                    row.append(self.PART)
                else:
                    block += 1
                    row.append(self.BLOCK)
            rows.append("{" + " ".join(row) + "}")
        img = tk.PhotoImage(width=n_c, height=n_r)
        img.put(" ".join(rows))
        self._img = img
        self._meta = (n_r, n_c, float(m.max_theta_deg), enum_name(m, "map_reference_frame"))
        bad = part + block
        pct = 100.0 * bad / seen if seen else 0.0
        self.info_var.set(
            f"{seen:,} sky cells observed · {bad} with reduced signal ({pct:.1f}%) · "
            f"updated {time.strftime('%H:%M')}")
        self._redraw()

    def _redraw(self):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 20 or h < 20:
            return
        if self._img is None or self._meta is None:
            c.create_text(w // 2, h // 2, text="No map yet", fill=DIM, font=F_SMALL)
            return
        n_r, n_c, max_theta, frame = self._meta
        n = max(n_r, n_c)
        LEGEND = 36                     # strip under the map for legend + note
        room = min(w - 8, h - LEGEND - 4)
        if room < 16:
            return
        # Tk only scales by whole numbers, so fit with zoom(a).subsample(b): the
        # largest a/b (b <= 6) that keeps the map inside the card.
        fits = [((room * d) // n, d) for d in range(1, 7) if (room * d) // n >= 1]
        if fits:
            a, b = max(fits, key=lambda ab: (ab[0] / ab[1], -ab[1]))
        else:                           # card smaller than n/6 px: shrink only
            a, b = 1, -(-n // room)
        img = self._img.zoom(a) if a > 1 else self._img
        self._shown = img.subsample(b) if b > 1 else img
        size = self._shown.width()
        cx, cy = w / 2.0, (h - LEGEND) / 2.0
        c.create_image(cx, cy, image=self._shown)
        r_out = size / 2.0
        c.create_oval(cx - r_out, cy - r_out, cx + r_out, cy + r_out, outline=BORDER)
        r_mid = r_out / 2.0
        c.create_oval(cx - r_mid, cy - r_mid, cx + r_mid, cy + r_mid,
                      outline=BORDER, dash=(2, 4))
        c.create_line(cx - 5, cy, cx + 5, cy, fill=TEXT)
        c.create_line(cx, cy - 5, cx, cy + 5, fill=TEXT)
        c.create_text(cx + r_mid * 0.71 + 2, cy - r_mid * 0.71, anchor="sw",
                      text=f"{max_theta / 2:.0f}°", fill=DIM, font=F_TINY)
        c.create_text(cx + r_out * 0.71 + 2, cy - r_out * 0.71, anchor="sw",
                      text=f"{max_theta:.0f}° off-axis", fill=DIM, font=F_TINY)
        # legend + frame note
        y = h - LEGEND + 4
        x = 8
        for color, label in ((self.CLEAR, "clear"), (self.PART, "reduced"),
                             (self.BLOCK, "blocked")):
            c.create_rectangle(x, y, x + 9, y + 9, fill=color, outline=BORDER)
            c.create_text(x + 13, y + 5, text=label, fill=TEXT, font=F_TINY, anchor="w")
            x += 72
        note = ("+ = panel normal (dish frame)" if frame == "FRAME_UT"
                else f"frame: {frame}")
        c.create_text(8, y + 15, text=note, fill=DIM, font=F_TINY, anchor="nw")


class OutagePanel:
    """Outages listed in the dish's get_history, newest first."""
    MAX_ROWS = 10

    def __init__(self, parent):
        self.frame = make_card(parent, "Recent Outages")
        self.summary_var = tk.StringVar(value="--")
        tk.Label(self.frame, textvariable=self.summary_var, bg=CARD, fg=DIM,
                 font=F_SMALL, anchor="w").pack(fill="x", padx=8)
        # A Text widget so the list can be selected and copied like the rest.
        self.text = tk.Text(self.frame, bg=CARD, fg=TEXT, font=F_SMALL,
                            relief="flat", bd=0, highlightthickness=0,
                            height=6, wrap="none", cursor="xterm")
        self.text.pack(fill="both", expand=True, padx=8, pady=(2, 6))
        self.text.configure(state="disabled")

    @staticmethod
    def gps_ns_to_unix(ns):
        return ns / 1e9 + GPS_EPOCH_UNIX - GPS_LEAP_S

    def update(self, outages):
        rows = sorted(((self.gps_ns_to_unix(o.start_timestamp_ns),
                        enum_name(o, "cause"), o.duration_ns / 1e9)
                       for o in outages), reverse=True)
        if rows:
            total = sum(r[2] for r in rows)
            self.summary_var.set(f"{len(rows)} outage(s) in the dish's history, "
                                 f"{total:.1f} s in all (local time)")
        else:
            self.summary_var.set("No outages in the dish's history")
        lines = []
        for t, cause, dur in rows[:self.MAX_ROWS]:
            when = datetime.datetime.fromtimestamp(t).strftime("%H:%M:%S")
            lines.append(f"{when}  {cause.replace('_', ' ').lower():<18}{dur:8.1f} s")
        if len(rows) > self.MAX_ROWS:
            lines.append(f"… {len(rows) - self.MAX_ROWS} older")
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", "\n".join(lines))
        self.text.configure(state="disabled")


# ---------------------------------------------------------------------------
# CSV data logger
# ---------------------------------------------------------------------------

LOG_FIELDS = [
    "timestamp_utc",
    "dl_mbps", "ul_mbps", "latency_ms", "drop_pct",
    "obstruction_pct", "currently_obstructed",
    "boresight_el_deg", "boresight_az_deg", "tilt_deg",
    "snr_above_noise_floor", "eth_mbps", "uptime_s",
    "dish_gps_valid", "dish_gps_sats", "attitude_uncertainty_deg",
    "desired_el_deg", "desired_az_deg",
    "gps_lat", "gps_lon", "gps_sats", "gps_quality",   # serial NMEA receiver
    "firmware", "country",
    "cum_dl_gb", "cum_ul_gb",
    "likely_sat", "likely_sat_sep_deg",
    # added for fw 2026.11 / Starlink Mini. tilt_deg above is now the dish's own
    # alignment_stats.tilt_angle_deg (the old quaternion formula logged 180 - tilt).
    "signal_quality", "power_w", "pointing_err_deg",
    "alerts", "outage", "sw_update",
]


class DataLogger:
    """Appends one CSV row per poll. Rotates to a new file at the UTC day boundary."""

    DATA_DIR = APP_DIR / "data"

    def __init__(self):
        self.DATA_DIR.mkdir(exist_ok=True)
        self._date = None
        self._fh   = None
        self._csv  = None

    @staticmethod
    def _header_matches(path):
        """True if the file's first row equals the current LOG_FIELDS."""
        try:
            with open(path, newline="", encoding="utf-8") as f:
                return next(csv.reader(f), None) == LOG_FIELDS
        except Exception:
            return False

    def _rotate(self):
        today = datetime.datetime.now(datetime.timezone.utc).date()
        if today == self._date and self._fh:
            return
        if self._fh:
            self._fh.close()
        self._date = today
        # Find a day-file that's either new or already uses the current schema, so
        # a column change (e.g. added likely_sat) never mixes widths within a file.
        base = f"starlink_{today.isoformat()}"
        path = self.DATA_DIR / f"{base}.csv"
        suffix = 1
        while path.exists() and not self._header_matches(path):
            suffix += 1
            path = self.DATA_DIR / f"{base}_{suffix}.csv"
        write_header = not path.exists()
        self._fh  = open(path, "a", newline="", encoding="utf-8")
        self._csv = csv.writer(self._fh)
        if write_header:
            self._csv.writerow(LOG_FIELDS)
        self._fh.flush()

    def log(self, row: dict):
        self._rotate()
        self._csv.writerow([row.get(f, "") for f in LOG_FIELDS])
        self._fh.flush()

    def close(self):
        if self._fh:
            self._fh.close()
            self._fh = None


# ---------------------------------------------------------------------------
# Optional "Likely satellite" estimate via TLE look-angle matching
# ---------------------------------------------------------------------------
#
# The local gRPC API never exposes which satellite the dish is talking to, so
# this is an *estimate*: download the public Starlink TLE catalog from CelesTrak,
# propagate every satellite with SGP4 to "now", convert each to a topocentric
# az/el as seen from the dish, and report whichever sits closest to the dish's
# reported boresight. Beam handoffs happen every ~15 s and several satellites can
# share a look-angle, so treat the result as a best-guess, not ground truth.
#
# Dependencies (sgp4 + numpy) are imported lazily; if missing, the feature stays
# disabled with a helpful message instead of breaking the dashboard.

def handoff_window(now=None):
    """Return (start, end) UTC datetimes bracketing the 15 s beam-scheduling window
    that contains `now`. Windows are anchored to HANDOFF_OFFSET seconds past each
    minute and repeat every HANDOFF_PERIOD, i.e. they begin at :12, :27, :42, :57."""
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    sec = now.second + now.microsecond * 1e-6
    k = math.floor((sec - HANDOFF_OFFSET) / HANDOFF_PERIOD)
    start_sec = HANDOFF_OFFSET + k * HANDOFF_PERIOD
    start = now.replace(second=0, microsecond=0) + datetime.timedelta(seconds=start_sec)
    return start, start + datetime.timedelta(seconds=HANDOFF_PERIOD)


class SatelliteMatcher:
    TLE_URL = ("https://celestrak.org/NORAD/elements/gp.php"
               "?GROUP=starlink&FORMAT=tle")
    CACHE   = APP_DIR / "data" / "starlink_tle.txt"
    REFRESH_H = 8       # re-download TLEs if cache older than this
    MIN_EL    = 10.0    # ignore satellites below this elevation (deg)

    def __init__(self):
        self._array = None     # sgp4 SatrecArray
        self._names = None
        self._np = None

    # -- public ---------------------------------------------------------
    def load(self):
        """Download/refresh the TLE cache and build the propagation array.
        Returns (ok: bool, message: str). Safe to call from a worker thread."""
        try:
            import numpy as np
            from sgp4.api import Satrec, SatrecArray
        except ImportError:
            return False, "needs 'pip install sgp4 numpy'"
        try:
            self._refresh_cache()
        except Exception as e:
            if not self.CACHE.exists():
                return False, f"TLE download failed: {e}"
            # fall back to stale cache rather than failing outright
        names, recs = [], []
        lines = [l.rstrip() for l in
                 self.CACHE.read_text(encoding="utf-8").splitlines() if l.strip()]
        i = 0
        while i + 2 < len(lines) + 1 and i + 2 <= len(lines) - 1:
            name, l1, l2 = lines[i], lines[i + 1], lines[i + 2]
            if l1.startswith("1 ") and l2.startswith("2 "):
                try:
                    recs.append(Satrec.twoline2rv(l1, l2))
                    names.append(name.strip())
                except Exception:
                    pass
                i += 3
            else:
                i += 1
        if not recs:
            return False, "no TLEs parsed"
        self._np = np
        self._names = names
        self._array = SatrecArray(recs)
        return True, f"{len(recs)} satellites"

    def match(self, lat_deg, lon_deg, az_deg, el_deg, alt_m=0.0, when=None):
        """Return (name, separation_deg, sat_az, sat_el) of the closest satellite,
        or None. Vectorized SGP4 over the whole catalog (~tens of ms).
        `when` (UTC datetime) fixes the propagation epoch; defaults to now."""
        if self._array is None:
            return None
        np = self._np
        from sgp4.api import jday
        now = when or datetime.datetime.now(datetime.timezone.utc)
        jd, fr = jday(now.year, now.month, now.day,
                      now.hour, now.minute, now.second + now.microsecond * 1e-6)
        err, r, _v = self._array.sgp4(np.array([jd]), np.array([fr]))
        r = r[:, 0, :] * 1000.0          # km -> m, TEME frame
        good = err[:, 0] == 0

        # Rotate TEME -> ECEF about Z by GMST (sub-0.1° accuracy, ample for ~1° matching)
        theta = self._gmst_rad(jd + fr)
        cT, sT = math.cos(theta), math.sin(theta)
        x, y, z = r[:, 0], r[:, 1], r[:, 2]
        xe = cT * x + sT * y
        ye = -sT * x + cT * y
        ze = z

        ox, oy, oz, e_hat, n_hat, u_hat = self._observer_ecef(lat_deg, lon_deg, alt_m)
        dx, dy, dz = xe - ox, ye - oy, ze - oz
        E = dx * e_hat[0] + dy * e_hat[1] + dz * e_hat[2]
        N = dx * n_hat[0] + dy * n_hat[1] + dz * n_hat[2]
        U = dx * u_hat[0] + dy * u_hat[1] + dz * u_hat[2]
        el = np.degrees(np.arctan2(U, np.hypot(E, N)))
        az = np.degrees(np.arctan2(E, N)) % 360.0

        # Angular separation between each satellite and the dish boresight
        el_b, az_b = math.radians(el_deg), math.radians(az_deg)
        el_r, az_r = np.radians(el), np.radians(az)
        cos_sep = (np.sin(el_r) * math.sin(el_b) +
                   np.cos(el_r) * math.cos(el_b) * np.cos(az_r - az_b))
        sep = np.degrees(np.arccos(np.clip(cos_sep, -1.0, 1.0)))

        mask = good & (el > self.MIN_EL)
        if not mask.any():
            return None
        sep_masked = np.where(mask, sep, 1e9)
        idx = int(np.argmin(sep_masked))
        return (self._names[idx], float(sep[idx]), float(az[idx]), float(el[idx]))

    def snapshot(self, lat_deg, lon_deg, alt_m=0.0, min_el=0.0):
        """For the current instant, return per-satellite arrays for the sky map:
        dict(name=[...], az=[...], el=[...], sublat=[...], sublon=[...]) for every
        satellite above min_el as seen from the dish. Vectorized; ~tens of ms."""
        if self._array is None:
            return None
        np = self._np
        from sgp4.api import jday
        now = datetime.datetime.now(datetime.timezone.utc)
        jd, fr = jday(now.year, now.month, now.day,
                      now.hour, now.minute, now.second + now.microsecond * 1e-6)
        err, r, _v = self._array.sgp4(np.array([jd]), np.array([fr]))
        r = r[:, 0, :] * 1000.0
        good = err[:, 0] == 0

        theta = self._gmst_rad(jd + fr)
        cT, sT = math.cos(theta), math.sin(theta)
        x, y, z = r[:, 0], r[:, 1], r[:, 2]
        xe = cT * x + sT * y          # ECEF (m)
        ye = -sT * x + cT * y
        ze = z

        # topocentric az/el from the dish
        ox, oy, oz, e_hat, n_hat, u_hat = self._observer_ecef(lat_deg, lon_deg, alt_m)
        dx, dy, dz = xe - ox, ye - oy, ze - oz
        E = dx * e_hat[0] + dy * e_hat[1] + dz * e_hat[2]
        N = dx * n_hat[0] + dy * n_hat[1] + dz * n_hat[2]
        U = dx * u_hat[0] + dy * u_hat[1] + dz * u_hat[2]
        el = np.degrees(np.arctan2(U, np.hypot(E, N)))
        az = np.degrees(np.arctan2(E, N)) % 360.0

        # sub-satellite geodetic lat/lon (Bowring) from ECEF
        a, f = 6378137.0, 1 / 298.257223563
        b = a * (1 - f)
        e2 = f * (2 - f)
        ep2 = (a * a - b * b) / (b * b)
        p = np.hypot(xe, ye)
        th = np.arctan2(ze * a, p * b)
        sublat = np.degrees(np.arctan2(ze + ep2 * b * np.sin(th) ** 3,
                                       p - e2 * a * np.cos(th) ** 3))
        sublon = np.degrees(np.arctan2(ye, xe))

        mask = good & (el > min_el)
        idx = np.nonzero(mask)[0]
        return {
            "name":   [self._names[i] for i in idx],
            "az":     az[idx].tolist(),
            "el":     el[idx].tolist(),
            "sublat": sublat[idx].tolist(),
            "sublon": sublon[idx].tolist(),
        }

    # -- internals ------------------------------------------------------
    def _refresh_cache(self):
        self.CACHE.parent.mkdir(exist_ok=True)
        if (self.CACHE.exists() and
                time.time() - self.CACHE.stat().st_mtime < self.REFRESH_H * 3600):
            return
        import urllib.request
        req = urllib.request.Request(
            self.TLE_URL, headers={"User-Agent": "starlink-dashboard"})
        data = urllib.request.urlopen(req, timeout=30).read().decode()
        if len(data) < 100 or "\n1 " not in ("\n" + data):
            raise RuntimeError("empty/invalid TLE response")
        self.CACHE.write_text(data, encoding="utf-8")

    @staticmethod
    def _observer_ecef(lat_deg, lon_deg, h):
        lat, lon = math.radians(lat_deg), math.radians(lon_deg)
        a, f = 6378137.0, 1 / 298.257223563
        e2 = f * (2 - f)
        sL, cL = math.sin(lat), math.cos(lat)
        sO, cO = math.sin(lon), math.cos(lon)
        N = a / math.sqrt(1 - e2 * sL * sL)
        ox = (N + h) * cL * cO
        oy = (N + h) * cL * sO
        oz = (N * (1 - e2) + h) * sL
        e_hat = (-sO, cO, 0.0)
        n_hat = (-sL * cO, -sL * sO, cL)
        u_hat = (cL * cO, cL * sO, sL)
        return ox, oy, oz, e_hat, n_hat, u_hat

    @staticmethod
    def _gmst_rad(jd_ut1):
        T = (jd_ut1 - 2451545.0) / 36525.0
        sec = (67310.54841 + (876600 * 3600 + 8640184.812866) * T
               + 0.093104 * T * T - 6.2e-6 * T * T * T)
        return math.radians((sec % 86400.0) / 240.0 % 360.0)


class BorderMap:
    """Fetches & caches a world admin-1 (states/provinces) GeoJSON and parses it
    into outline rings (coastlines + state/country borders) for the sky map."""
    URL = ("https://raw.githubusercontent.com/nvkelso/natural-earth-vector/"
           "master/geojson/ne_50m_admin_1_states_provinces.geojson")
    CACHE = APP_DIR / "data" / "geo_borders.json"
    REFRESH_DAYS = 30

    def __init__(self):
        self.rings = None   # list of (lons, lats, bbox=(minlon,minlat,maxlon,maxlat))

    def load(self):
        """Download/cache and parse. Returns (ok, message). Worker-thread safe."""
        import json
        try:
            self._refresh()
        except Exception as e:
            if not self.CACHE.exists():
                return False, f"map download failed: {e}"
        try:
            gj = json.loads(self.CACHE.read_text(encoding="utf-8"))
        except Exception as e:
            return False, f"map parse failed: {e}"
        rings = []
        for feat in gj.get("features", []):
            geom = feat.get("geometry") or {}
            t, coords = geom.get("type"), geom.get("coordinates")
            polys = [coords] if t == "Polygon" else (coords if t == "MultiPolygon" else [])
            for poly in polys:
                for ring in poly:                       # exterior + holes
                    lons = [p[0] for p in ring if len(p) >= 2]
                    lats = [p[1] for p in ring if len(p) >= 2]
                    if len(lons) >= 2:
                        rings.append((lons, lats,
                                      (min(lons), min(lats), max(lons), max(lats))))
        if not rings:
            return False, "no border rings parsed"
        self.rings = rings
        return True, f"{len(rings)} border rings"

    def _refresh(self):
        self.CACHE.parent.mkdir(exist_ok=True)
        if (self.CACHE.exists() and
                time.time() - self.CACHE.stat().st_mtime < self.REFRESH_DAYS * 86400):
            return
        import urllib.request
        req = urllib.request.Request(self.URL, headers={"User-Agent": "starlink-dashboard"})
        data = urllib.request.urlopen(req, timeout=60).read()
        if len(data) < 1000:
            raise RuntimeError("empty geojson")
        self.CACHE.write_bytes(data)


class SkyMapPanel:
    """Top-down, dish-centered sky map: coastline/state/country borders, a fixed-scale
    view with a reference ring, all Starlink sub-satellite points (re-propagated every
    poll so they move), and the likely satellite highlighted with a line to the dish."""
    VIEW_HALF_KM = 450.0   # fixed left/right half-range (center -> left/right edge)
    RING_KM      = 200.0   # reference ring radius

    def __init__(self, parent, sat_enabled_var, on_toggle, status_var):
        self.frame = make_card(parent, "Satellite Sky Map")
        ctl = tk.Frame(self.frame, bg=CARD)
        ctl.pack(fill="x", padx=8)
        tk.Checkbutton(ctl, text="Track satellites (TLE)", variable=sat_enabled_var,
                       command=on_toggle, bg=CARD, fg=DIM, selectcolor=BG,
                       activebackground=CARD, activeforeground=TEXT, font=F_SMALL,
                       bd=0, highlightthickness=0, cursor="hand2").pack(side="left")
        # (The old per-sector obstruction overlay was removed: it drew field 1028,
        #  which reflection shows is initialization_duration_seconds, not sector data.
        #  The real per-direction obstruction map is a separate get_obstruction_map call.)
        self.show_obstr = tk.BooleanVar(value=False)
        tk.Label(ctl, textvariable=status_var, bg=CARD, fg=DIM, font=F_TINY,
                 anchor="e").pack(side="right")
        self.canvas = tk.Canvas(self.frame, bg="#0a0f16", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, padx=6, pady=(2, 6))
        self.borders = None
        self._last = None
        self._sectors = None      # latest 10 per-sector values, for the overlay
        self._overlay_img = None  # keep a ref so Tk doesn't GC the PhotoImage
        self.canvas.bind("<Configure>", lambda e: self._redraw())

    def set_sectors(self, vals):
        self._sectors = vals

    def set_borders(self, rings):
        self.borders = rings
        self._redraw()

    def update(self, dish_lat, dish_lon, snap, likely_name, likely_sep, baz, bel):
        self._last = (dish_lat, dish_lon, snap, likely_name, likely_sep, baz, bel)
        self._redraw()

    @staticmethod
    def _gc_km(lat1, lon1, lat2, lon2):
        dlat, dlon = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
        a = (math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) *
             math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2)
        return 6371.0 * 2 * math.asin(math.sqrt(a))

    def _redraw(self):
        # Contain any drawing error: a bad frame shows a note and is logged, but
        # never propagates to take the app down.
        try:
            self._redraw_impl()
        except Exception:
            import traceback
            traceback.print_exc()
            try:
                self.canvas.delete("all")
                self.canvas.create_text(8, 8, anchor="nw", fill=RED, font=F_TINY,
                                         text="sky map: draw error (logged)")
            except Exception:
                pass

    def _redraw_impl(self):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w < 10 or h < 10:
            return
        if not self._last:
            c.create_text(w // 2, h // 2, text="Acquiring satellites…",
                          fill=DIM, font=F_SMALL)
            return
        dish_lat, dish_lon, snap, likely, sep, baz, bel = self._last
        if dish_lat is None:
            c.create_text(w // 2, h // 2, text="Need a dish GPS fix for the sky map",
                          fill=DIM, font=F_SMALL)
            return

        cx, cy = w / 2.0, h / 2.0
        margin = 16
        # Fixed scale: the left/right edges are VIEW_HALF_KM from the dish, so the
        # zoom never changes with the satellite geometry.
        ppk = (w / 2.0 - margin) / self.VIEW_HALF_KM
        li = snap["name"].index(likely) if (snap and likely in snap["name"]) else -1
        coslat = max(0.1, math.cos(math.radians(dish_lat)))

        def proj(lat, lon):
            north = (lat - dish_lat) * 111.32
            east = (lon - dish_lon) * 111.32 * coslat
            x = cx + east * ppk
            y = cy - north * ppk
            # Guard against non-finite or absurd coordinates, which can throw a
            # TclError deep in the canvas; off-canvas points clip harmlessly.
            if not (math.isfinite(x) and math.isfinite(y)):
                return -1.0e4, -1.0e4
            return max(-3.2e4, min(3.2e4, x)), max(-3.2e4, min(3.2e4, y))

        # visible half-extents (km) -> view bbox for border/graticule culling
        half_w_km = self.VIEW_HALF_KM
        half_h_km = (h / 2.0 - margin) / ppk
        dlat = half_h_km / 111.32
        dlon = half_w_km / (111.32 * coslat)
        vb = (dish_lon - dlon, dish_lat - dlat, dish_lon + dlon, dish_lat + dlat)

        # --- borders / coastlines (only rings overlapping the view) ---
        if self.borders:
            for lons, lats, bbox in self.borders:
                if bbox[2] < vb[0] or bbox[0] > vb[2] or bbox[3] < vb[1] or bbox[1] > vb[3]:
                    continue
                flat = []
                for lon, lat in zip(lons, lats):
                    x, y = proj(lat, lon)
                    flat.extend((x, y))
                if len(flat) >= 4:
                    c.create_line(*flat, fill="#2c3a4a", width=1)

        # --- lat/lon graticule ---
        step = 2 if (vb[2] - vb[0]) > 8 else 1
        lo = math.floor(vb[0])
        while lo <= math.ceil(vb[2]):
            x0, y0 = proj(vb[1], lo); x1, y1 = proj(vb[3], lo)
            c.create_line(x0, y0, x1, y1, fill="#172029")
            lo += step
        la = math.floor(vb[1])
        while la <= math.ceil(vb[3]):
            x0, y0 = proj(la, vb[0]); x1, y1 = proj(la, vb[2])
            c.create_line(x0, y0, x1, y1, fill="#172029")
            la += step

        # --- translucent per-sector obstruction overlay (drawn under the ring/sats) ---
        if self.show_obstr.get() and self._sectors:
            self._draw_obstruction(c, cx, cy, w, h, self.RING_KM * ppk)

        # --- reference ring ---
        rp = self.RING_KM * ppk
        c.create_oval(cx - rp, cy - rp, cx + rp, cy + rp, outline=BLUE, dash=(3, 3))
        # label on the ring's right side: stays on-canvas when the card is short
        c.create_text(cx + rp + 4, cy - 8, anchor="w",
                      text=f"{self.RING_KM:.0f} km", fill=BLUE, font=F_TINY)

        # --- boresight direction (extend well past the edge; tk clips it) ---
        if baz is not None:
            reach = math.hypot(w, h)
            bx = cx + math.sin(math.radians(baz)) * reach
            by = cy - math.cos(math.radians(baz)) * reach
            c.create_line(cx, cy, bx, by, fill=ORANGE, dash=(2, 4))

        # --- satellites ---
        n_in = 0
        if snap:
            for k in range(len(snap["name"])):
                if k == li:
                    continue
                x, y = proj(snap["sublat"][k], snap["sublon"][k])
                if -20 <= x <= w + 20 and -20 <= y <= h + 20:
                    n_in += 1
                    c.create_oval(x - 2, y - 2, x + 2, y + 2, fill=TEAL, outline="")

        # --- likely satellite highlight (drawn last, on top) ---
        if li >= 0:
            x, y = proj(snap["sublat"][li], snap["sublon"][li])
            c.create_line(cx, cy, x, y, fill=YELLOW, width=2)
            c.create_oval(x - 6, y - 6, x + 6, y + 6, outline=YELLOW, width=2, fill=RED)
            tag = likely if not sep else f"{likely}  Δ{sep}°"
            c.create_text(x, y - 12, text=tag, fill=YELLOW, font=F_SMALL)
            n_in += 1

        # --- dish marker ---
        c.create_oval(cx - 4, cy - 4, cx + 4, cy + 4, fill=GREEN, outline=BG)
        c.create_text(cx, cy + 11, text="DISH", fill=GREEN, font=F_TINY)

        # --- north indicator (map is north-up) ---
        nx, ny = w - 20, 32
        c.create_line(nx, ny, nx, ny - 18, fill=TEXT, width=2,
                      arrow="last", arrowshape=(7, 9, 3))
        c.create_text(nx, ny - 27, text="N", fill=TEXT, font=F_SMALL)

        # --- info overlay ---
        info = f"{n_in} sats shown · {self.VIEW_HALF_KM:.0f} km L/R"
        if baz is not None:
            info += f" · boresight {baz % 360:.0f}°az {bel:.0f}°el"
        c.create_text(8, 8, text=info, fill=DIM, font=F_TINY, anchor="nw")

    # ------------------------------------------------------------------
    # Prototype obstruction overlay
    # ------------------------------------------------------------------
    # The dish's per-sector map (field 1028) is azimuth-only and coarse (10 wedges
    # of 36°). We render it as translucent red pie-wedges radiating from the dish:
    # the lower a sector's value, the more likely that bearing is obstructed, so the
    # redder/more opaque the wedge. NOTE the sector->azimuth alignment (sector 1 =
    # north, clockwise) is an assumption; the elevation dimension is absent, so a
    # wedge shades a whole bearing rather than a specific sky patch.
    SECTOR_LO, SECTOR_HI = 20.0, 50.0   # same value scale as the per-sector chart
    OBSTR_MAX_ALPHA = 90                # subtle: peak opacity out of 255

    def _draw_obstruction(self, c, cx, cy, w, h, r_inner):
        """Shade each azimuth sector as an annular wedge from r_inner out to the
        edge - the outer band only, since obstructions live near the horizon (low
        elevation = far from the dish). Inside r_inner (near-overhead) stays clear."""
        vals = self._sectors
        if not vals:
            return
        R = math.hypot(w, h)            # reach the corners
        r_inner = max(8.0, r_inner)
        lo, hi = self.SECTOR_LO, self.SECTOR_HI
        try:
            from PIL import Image, ImageDraw, ImageTk
            img = Image.new("RGBA", (max(1, w), max(1, h)), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)                 # replaces pixels (incl. alpha)
            drew = False
            for i, val in enumerate(vals[:10]):
                frac = max(0.0, min(1.0, (val - lo) / (hi - lo)))   # 1 clear, 0 blocked
                obstr = 1.0 - frac
                if obstr <= 0.05:
                    continue
                drew = True
                az = i * 36.0
                # compass az -> PIL angle (image y-down, 0=east, clockwise): az - 90
                start = az - 18 - 90 + 360
                a = int(8 + obstr * self.OBSTR_MAX_ALPHA)
                d.pieslice([cx - R, cy - R, cx + R, cy + R], start, start + 36,
                           fill=(248, 81, 73, a))
            if drew:
                # punch out the inner disc -> annulus (ImageDraw replaces alpha)
                d.ellipse([cx - r_inner, cy - r_inner, cx + r_inner, cy + r_inner],
                          fill=(0, 0, 0, 0))
                self._overlay_img = ImageTk.PhotoImage(img)
                c.create_image(0, 0, anchor="nw", image=self._overlay_img)
        except Exception:
            # zero-dependency fallback: stippled outer wedges (dithered transparency)
            for i, val in enumerate(vals[:10]):
                obstr = 1.0 - max(0.0, min(1.0, (vals[i] - lo) / (hi - lo)))
                if obstr <= 0.1:
                    continue
                az = i * 36.0
                c.create_arc(cx - R, cy - R, cx + R, cy + R,
                             start=(90 - (az + 18)) % 360, extent=36,
                             style="pieslice", outline="", fill=RED, stipple="gray12")


LOCATION_FILE = APP_DIR / "location.json"

def _load_config():
    try:
        import json
        d = json.loads(LOCATION_FILE.read_text())
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}

def _save_config(d):
    import json
    LOCATION_FILE.write_text(json.dumps(d, indent=2))

def load_saved_location():
    """Return (lat, lon, label) from disk, or (None, None, '')."""
    d = _load_config()
    return d.get("lat"), d.get("lon"), d.get("label", "")

def save_location(lat, lon, label=""):
    d = _load_config()
    d.update({"lat": lat, "lon": lon, "label": label})
    _save_config(d)

def load_gps_port():
    """Return persisted GPS port, or GPS_PORT default."""
    return _load_config().get("gps_port", GPS_PORT)

def save_gps_port(port):
    d = _load_config()
    d["gps_port"] = port
    _save_config(d)


class LocationPanel:
    """Two-column panel: ground station (IP-based) on left, user-set dish location on right."""

    def __init__(self, parent, on_set_location):
        self.frame = make_card(parent, "Location")
        self._on_set = on_set_location

        body = tk.Frame(self.frame, bg=CARD)
        body.pack(fill="both", expand=True, padx=4, pady=2)
        # Equal, fixed-share columns so neither side can grow into the other.
        body.columnconfigure(0, weight=1, uniform="loc")
        body.columnconfigure(1, weight=1, uniform="loc")

        # --- Ground station column ---
        gs_hdr = tk.Label(body, text="Ground (IP)", bg=CARD, fg=ORANGE,
                          font=F_SMALL, anchor="w")
        gs_hdr.grid(row=0, column=0, sticky="w", padx=6, pady=(2, 0))

        self._gs = {}
        gs_keys = [("Lat/Lon", "gs_latlon"), ("City", "gs_city"),
                   ("Region", "gs_region"), ("ISP", "gs_isp"), ("IP", "gs_ip")]
        for r, (label, key) in enumerate(gs_keys, start=1):
            tk.Label(body, text=f"{label}:", bg=CARD, fg=DIM,
                     font=F_SMALL, anchor="w").grid(
                         row=r, column=0, sticky="w", padx=(10, 2))
            var = tk.StringVar(value="--")
            # width-bounded so long values still clip-and-scroll rather than
            # spilling over the divider; the wide two-column panel fits full values
            e = copyable_label(body, var, font=F_SMALL, justify="right", width=18)
            e.grid(row=r, column=0, sticky="e", padx=(0, 6))
            self._gs[key] = var

        # --- Separator (only spans the two data columns, not the full-width controls) ---
        tk.Frame(body, bg=BORDER, width=1).grid(
            row=0, column=0, rowspan=6, sticky="nse", padx=2)

        # --- Dish location column ---
        self._dish_hdr_var = tk.StringVar(value="Dish (set)")
        dish_hdr = tk.Label(body, textvariable=self._dish_hdr_var, bg=CARD, fg=TEAL,
                            font=F_SMALL, anchor="w")
        dish_hdr.grid(row=0, column=1, sticky="w", padx=6, pady=(2, 0))

        # GPS status row
        self._gps_var = tk.StringVar(value="GPS: --")
        self._gps_label = tk.Label(body, textvariable=self._gps_var, bg=CARD, fg=DIM,
                                   font=F_SMALL, anchor="w")
        self._gps_label.grid(row=1, column=1, sticky="w", padx=(10, 2))

        self._dish = {}
        # Lat/Lon row
        tk.Label(body, text="Lat/Lon:", bg=CARD, fg=DIM,
                 font=F_SMALL, anchor="w").grid(row=2, column=1, sticky="w", padx=(10, 2))
        _ll_var = tk.StringVar(value="--")
        self._dish["dish_latlon"] = _ll_var
        copyable_label(body, _ll_var, fg=TEAL, font=F_SMALL, justify="right",
                       width=18).grid(row=2, column=1, sticky="e", padx=(0, 6))
        # Label row
        tk.Label(body, text="Label:", bg=CARD, fg=DIM,
                 font=F_SMALL, anchor="w").grid(row=3, column=1, sticky="w", padx=(10, 2))
        _lbl_var = tk.StringVar(value="--")
        self._dish["dish_label"] = _lbl_var
        copyable_label(body, _lbl_var, fg=TEAL, font=F_SMALL, justify="right",
                       width=18).grid(row=3, column=1, sticky="e", padx=(0, 6))

        # Distance row
        tk.Label(body, text="Distance:", bg=CARD, fg=DIM,
                 font=F_SMALL, anchor="w").grid(row=4, column=1, sticky="w", padx=(10, 2))
        self._dist_var = tk.StringVar(value="--")
        copyable_label(body, self._dist_var, fg=YELLOW,
                       font=F_SMALL_BOLD, width=24).grid(
            row=5, column=1, sticky="w", padx=(10, 2))

        # GPS port selector + buttons span the FULL panel width (both columns)
        # so the controls have room and never clip against the narrow columns.
        port_frame = tk.Frame(body, bg=CARD)
        port_frame.grid(row=6, column=0, columnspan=2, sticky="w", padx=8, pady=(5, 1))

        tk.Label(port_frame, text="GPS Port:", bg=CARD, fg=DIM,
                 font=F_SMALL).pack(side="left")

        self._port_var = tk.StringVar(value=GPS_PORT)
        self._port_combo = ttk.Combobox(
            port_frame, textvariable=self._port_var,
            width=7, font=F_SMALL, state="readonly")
        self._port_combo.pack(side="left", padx=(4, 0))
        self._port_combo.bind("<ButtonPress>", self._refresh_ports)

        btn_frame = tk.Frame(body, bg=CARD)
        btn_frame.grid(row=7, column=0, columnspan=2, sticky="w", padx=8, pady=(0, 6))
        self._connect_btn = tk.Button(
            btn_frame, text="Connect GPS", command=self._on_connect_gps,
            bg=BORDER, fg=TEXT, font=F_SMALL,
            relief="flat", cursor="hand2", padx=6, pady=2)
        self._connect_btn.pack(side="left", padx=(0, 5))
        tk.Button(btn_frame, text="Set Manual…", command=self._on_set,
                  bg=BORDER, fg=TEXT, font=F_SMALL,
                  relief="flat", cursor="hand2", padx=6, pady=2).pack(side="left")

        # Live NMEA feed — raw serial sentences, 5 visible lines, auto-scrolling
        tk.Label(body, text="NMEA feed:", bg=CARD, fg=DIM, font=F_SMALL,
                 anchor="w").grid(row=8, column=0, columnspan=2,
                                  sticky="w", padx=8, pady=(2, 0))
        self._nmea_text = tk.Text(
            body, height=5, bg=BG, fg=TEAL, font=F_TINY, wrap="none",
            relief="flat", bd=0, highlightthickness=1, highlightbackground=BORDER,
            state="disabled", cursor="xterm")
        self._nmea_text.grid(row=9, column=0, columnspan=2, sticky="nsew",
                             padx=8, pady=(0, 6))
        body.rowconfigure(9, weight=1)

        self._gs_lat = None
        self._gs_lon = None
        self._dish_lat = None
        self._dish_lon = None
        self._on_connect_gps_cb = None  # set by Dashboard after construction

    def _refresh_ports(self, _event=None):
        ports = list_serial_ports()
        current = self._port_var.get()
        # Always keep the currently selected port in the list even if not detected
        if current and current not in ports:
            ports = [current] + ports
        if not ports:
            ports = [GPS_PORT]
        self._port_combo["values"] = ports
        if not self._port_var.get():
            self._port_var.set(ports[0])

    def _on_connect_gps(self):
        if self._on_connect_gps_cb:
            self._on_connect_gps_cb(self._port_var.get())

    def set_ground_station(self, lat, lon, city, region, isp, ip):
        self._gs_lat, self._gs_lon = lat, lon
        self._gs["gs_latlon"].set(f"{lat:.4f}, {lon:.4f}")
        self._gs["gs_city"].set(city)
        self._gs["gs_region"].set(region)
        self._gs["gs_isp"].set(isp)
        self._gs["gs_ip"].set(ip)
        self._update_distance()

    def set_gps_connecting(self, port):
        self._gps_var.set(f"GPS: connecting {port}…")
        self._gps_label.config(fg=DIM)

    def append_nmea(self, line):
        """Append one raw NMEA sentence to the feed box and auto-scroll (UI thread)."""
        t = self._nmea_text
        t.config(state="normal")
        t.insert("end", line + "\n")
        # cap the buffer so it cannot grow without bound
        if int(t.index("end-1c").split(".")[0]) > 200:
            t.delete("1.0", "2.0")
        t.see("end")
        t.config(state="disabled")

    def set_gps_status(self, lat, lon, quality, num_sats):
        """Called via root.after from the GPS reader thread."""
        sats_txt = f" ({num_sats} sats)" if num_sats else ""
        if quality == -1:
            self._gps_var.set("GPS: pyserial not installed")
            self._gps_label.config(fg=RED)
        elif quality == -2:
            self._gps_var.set("GPS: port unavailable")
            self._gps_label.config(fg=RED)
        elif quality == 0 or lat is None:
            # Distinguish between initial acquisition and re-acquisition after fix loss
            current = self._dish_hdr_var.get()
            if "GPS" in current and "set" not in current:
                self._gps_var.set(f"GPS: Reacquiring…{sats_txt}")
            else:
                self._gps_var.set(f"GPS: Acquiring…{sats_txt}")
            self._gps_label.config(fg=YELLOW)
        else:
            self._gps_var.set(f"GPS: Fixed{sats_txt}")
            self._gps_label.config(fg=GREEN)
            self._dish_hdr_var.set("Dish (GPS)")
            self.set_dish_location(lat, lon, "GPS Fix")

    def set_dish_location(self, lat, lon, label=""):
        self._dish_lat, self._dish_lon = lat, lon
        self._dish["dish_latlon"].set(f"{lat:.4f}, {lon:.4f}")
        self._dish["dish_label"].set(label or "")
        self._update_distance()

    def _update_distance(self):
        if None in (self._gs_lat, self._gs_lon, self._dish_lat, self._dish_lon):
            return
        km = _haversine_km(self._dish_lat, self._dish_lon,
                           self._gs_lat, self._gs_lon)
        self._dist_var.set(f"{km:.0f} km to ground station")


def list_serial_ports():
    """Return sorted list of available COM port names."""
    try:
        import serial.tools.list_ports
        ports = [p.device for p in serial.tools.list_ports.comports()]
        return sorted(ports, key=lambda s: int(s.replace("COM", "")) if s.startswith("COM") else 0)
    except Exception:
        return []


def _nmea_to_deg(value, hemi):
    """Convert NMEA DDDMM.MMMM + hemisphere char to signed decimal degrees."""
    if not value or not hemi:
        return None
    try:
        raw = float(value)
    except ValueError:
        return None
    deg = int(raw / 100)
    minutes = raw - deg * 100
    result = deg + minutes / 60.0
    if hemi in ("S", "W"):
        result = -result
    return result


class GpsReader:
    """Background thread that reads NMEA sentences from a serial port and parses position."""

    def __init__(self, port, baud, on_update, on_raw=None):
        self._on_update = on_update  # callable(lat_or_None, lon_or_None, quality, num_sats)
        self._on_raw = on_raw        # callable(raw_nmea_line) for the live feed display
        self._stop = threading.Event()
        self._sats_in_view = 0   # accumulated from GSV sentences
        self._thread = threading.Thread(
            target=self._run, args=(port, baud), daemon=True, name="gps-reader")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _run(self, port, baud):
        try:
            import serial
        except ImportError:
            self._on_update(None, None, -1, 0)  # serial not installed
            return

        while not self._stop.is_set():
            try:
                with serial.Serial(port, baud, timeout=2) as ser:
                    while not self._stop.is_set():
                        try:
                            raw = ser.readline()
                            line = raw.decode("ascii", errors="ignore").strip()
                            if self._on_raw and line.startswith("$"):
                                self._on_raw(line)
                            self._parse(line)
                        except Exception:
                            pass
            except Exception:
                # Port unavailable — retry after a pause
                self._on_update(None, None, -2, 0)
                self._stop.wait(5)

    def _parse(self, line):
        if not line.startswith("$") or "*" not in line:
            return
        payload = line.split("*")[0]
        parts = payload.split(",")
        sentence = parts[0][1:]  # e.g. "GPGGA"

        if sentence in ("GPGGA", "GNGGA", "GLGGA"):
            # $xxGGA,time,lat,NS,lon,EW,quality,num_sats,...
            if len(parts) < 9:
                return
            quality = int(parts[6]) if parts[6].isdigit() else 0
            tracked = int(parts[7]) if parts[7].isdigit() else 0
            # prefer GSV in-view count when available; fall back to tracked count
            num_sats = self._sats_in_view if self._sats_in_view else tracked
            lat = _nmea_to_deg(parts[2], parts[3])
            lon = _nmea_to_deg(parts[4], parts[5])
            self._on_update(lat, lon, quality, num_sats)

        elif sentence in ("GPRMC", "GNRMC", "GLRMC"):
            # $xxRMC,time,status,lat,NS,lon,EW,...
            if len(parts) < 7:
                return
            status = parts[2]  # A=active, V=void
            lat = _nmea_to_deg(parts[3], parts[4])
            lon = _nmea_to_deg(parts[5], parts[6])
            quality = 1 if status == "A" else 0
            self._on_update(lat, lon, quality, self._sats_in_view)

        elif sentence.endswith("GSV"):
            # $xxGSV,numMsg,msgNum,numSVsInView,...
            # Accumulate total-in-view across all constellations; take the max seen
            if len(parts) >= 4 and parts[3].isdigit():
                count = int(parts[3])
                if count > self._sats_in_view:
                    self._sats_in_view = count


def _haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat/2)**2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon/2)**2
    return R * 2 * math.asin(math.sqrt(a))


def place_on_screen(win, w, h):
    """Open a window at w x h, shrunk to fit the desktop's work area (the screen
    less the taskbar), and placed so its title bar and bottom edge both show.

    Left to Windows, a new window lands about 60-100 px down the screen, so on a
    960-px-tall desktop (1200 px at 125% scaling) an 820-860 px window ends under
    the taskbar. Tk here is DPI-unaware, so the work area Windows reports is in
    the same scaled pixels as Tk's geometry."""
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    left, top, right, bottom = 0, 0, sw, sh - 48      # fallback: typical taskbar
    if sys.platform.startswith("win"):
        try:
            import ctypes
            from ctypes import wintypes
            r = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0):
                left, top, right, bottom = r.left, r.top, r.right, r.bottom
        except Exception:
            pass
    chrome_w, chrome_h = 16, 40       # borders + title bar, outside Tk's w x h
    w = max(1, min(w, right - left - chrome_w))
    h = max(1, min(h, bottom - top - chrome_h))
    x = left + max(0, (right - left - w - chrome_w) // 2)
    y = top + max(0, (bottom - top - h - chrome_h) // 2)
    win.geometry(f"{w}x{h}+{x}+{y}")


# ---------------------------------------------------------------------------
# Main Dashboard
# ---------------------------------------------------------------------------

class Dashboard:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("Starlink Monitor")
        root.configure(bg=BG)
        place_on_screen(root, 1200, 820)
        root.minsize(1000, 700)

        init_fonts(root)             # create scalable named fonts before any widgets
        self._build_ui()
        self._build_detail_window()
        # Live font scaling: rescale text as either window is resized (clamped range)
        self._font_scaler = FontScaler()
        attach_font_scaling(root, self._font_scaler, 1200, 760)
        attach_font_scaling(self._detail, self._font_scaler, 1000, 860)
        self._client = None
        self._error_count = 0
        self._obstr_event_count = 0
        self._cum_dl_gb = 0.0   # cumulative download since dashboard start
        self._cum_ul_gb = 0.0   # cumulative upload since dashboard start
        self._obstr_last_event_time = None
        self._last_gps = {}   # latest GPS fix: lat, lon, sats, quality
        self._logger = DataLogger()
        # "Likely satellite" TLE matcher (detail window, on by default)
        self._sat_matcher = SatelliteMatcher()
        self._sat_on = False           # plain mirror of the tk checkbox (thread-safe read)
        self._sat_loaded = False
        self._last_boresight = None    # (el, az) from most recent status
        self._sat_window_start = None  # start of the handoff window we last matched for
        self._sat_base_status = ""     # sat status line sans the live countdown suffix
        self._last_sat_name = ""       # most recent likely-satellite match (for logging)
        self._last_sat_sep = ""
        # Fixed (unmotorized) panel - the Mini and Gen3 Standard. Set from
        # alignment_stats.has_actuators on each status poll.
        self._fixed_panel = False
        self._power_w = None           # latest power_in sample from get_history (W)
        self._refused = set()          # side requests this dish refuses (until reconnect)
        self._next_hist = self._next_map = self._next_diag = 0.0
        self._border_map = BorderMap()  # coastline/state/country borders for the sky map
        threading.Thread(target=self._load_borders, daemon=True).start()
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()
        threading.Thread(target=self._fetch_location, daemon=True).start()
        # Restore saved dish location if present (GPS will override when it gets a fix)
        lat, lon, label = load_saved_location()
        if lat is not None:
            self.location_panel.set_dish_location(lat, lon, label)
        # Start GPS reader; populate port combo with available ports
        self._gps_reader = None
        self.location_panel._on_connect_gps_cb = self._reconnect_gps
        self.location_panel._refresh_ports()
        saved_port = load_gps_port()
        self.location_panel._port_var.set(saved_port)
        self._reconnect_gps(saved_port)
        # Satellite estimate is on by default — kick off the TLE load now
        # (the checkbox command only fires on user clicks, not on initial value)
        if self._sat_enabled.get():
            self._on_toggle_sat()

    # ------------------------------------------------------------------
    # Optional "Likely satellite" TLE estimate
    # ------------------------------------------------------------------
    def _on_toggle_sat(self):
        self._sat_on = self._sat_enabled.get()
        if not self._sat_on:
            self._sat_status_var.set("")
            self.detail_info.set("Likely Sat", "--", DIM)
            return
        if self._sat_loaded:
            self._sat_status_var.set("Sat: matching…")
            self._sat_window_start = None   # force a match on next poll
        else:
            self._sat_status_var.set("Sat: loading TLE catalog…")
            threading.Thread(target=self._load_sat_tle, daemon=True).start()

    def _load_sat_tle(self):
        ok, msg = self._sat_matcher.load()
        self._sat_loaded = ok
        self._sat_window_start = None
        self.root.after(0, self._sat_status_var.set,
                        f"TLE: {msg}" if ok else f"Sat unavailable — {msg}")

    def _maybe_match_satellite(self):
        """Runs in the poll thread. The dish holds one satellite per 15 s handoff
        window, so re-match only when the window rolls over; otherwise just refresh
        the countdown to the next handoff. Vectorized, never blocks the UI."""
        if not (self._sat_on and self._sat_loaded):
            return
        now = datetime.datetime.now(datetime.timezone.utc)
        start, end = handoff_window(now)
        remain = (end - now).total_seconds()
        if self._sat_window_start == start:
            # still inside the current lock window: identity is unchanged, tick clock
            self.root.after(0, self._update_handoff_countdown, remain)
            return
        bs = self._last_boresight
        lat = self.location_panel._dish_lat
        lon = self.location_panel._dish_lon
        if bs is None or lat is None or lon is None:
            self.root.after(0, self._show_sat_match, None, "need GPS fix + pointing", remain)
            return
        self._sat_window_start = start
        try:
            # Evaluate at `now` so boresight and satellite positions are contemporaneous;
            # the result then stands for the remainder of this handoff window.
            res = self._sat_matcher.match(lat, lon, bs[1], bs[0], when=now)
        except Exception as e:
            self.root.after(0, self._show_sat_match, None, str(e)[:40], remain)
            return
        self.root.after(0, self._show_sat_match, res, None, remain)

    def _load_borders(self):
        ok, _msg = self._border_map.load()
        if ok:
            self.root.after(0, self.sky_map.set_borders, self._border_map.rings)

    def _update_sky_map(self):
        """Runs in the poll thread every cycle: snapshot all sats and redraw the map."""
        if not (self._sat_on and self._sat_loaded):
            return
        lat = self.location_panel._dish_lat
        lon = self.location_panel._dish_lon
        if lat is None or lon is None:
            self.root.after(0, self.sky_map.update,
                            None, None, None, None, None, None, None)
            return
        try:
            snap = self._sat_matcher.snapshot(lat, lon, min_el=20.0)
        except Exception:
            return
        bs = self._last_boresight
        baz = bs[1] if bs else None
        bel = bs[0] if bs else None
        self.root.after(0, self.sky_map.update, lat, lon, snap,
                        self._last_sat_name, self._last_sat_sep, baz, bel)

    def _show_sat_match(self, res, err, remain=None):
        if err:
            self.detail_info.set("Likely Sat", "--", DIM)
            self._sat_base_status = f"Sat: {err}"
            self._last_sat_name, self._last_sat_sep = "", ""
        elif not res:
            self.detail_info.set("Likely Sat", "no sat above horizon", DIM)
            self._sat_base_status = "Sat: no satellite above horizon"
            self._last_sat_name, self._last_sat_sep = "", ""
        else:
            name, sep, _saz, _sel = res
            if self._fixed_panel:
                # A fixed panel steers its beam electronically, tens of degrees off
                # its face normal, so nearness to the normal says little about
                # which satellite is in use: no good/bad color, and say so.
                color = TEXT
                self._sat_base_status = f"Sat: Δ{sep:.1f}° off panel normal (a guess)"
            else:
                color = GREEN if sep < 3 else (YELLOW if sep < 8 else ORANGE)
                self._sat_base_status = (f"Sat: nearest in catalog, "
                                         f"Δ{sep:.1f}° from boresight")
            self.detail_info.set("Likely Sat", f"{name} Δ{sep:.1f}°", color)
            self._last_sat_name, self._last_sat_sep = name, f"{sep:.2f}"
        self._update_handoff_countdown(remain)

    def _update_handoff_countdown(self, remain):
        """Append the live 'next handoff in N s' countdown to the sat status line.
        The dish may switch satellites when this reaches zero (or hold the same one)."""
        base = self._sat_base_status
        if base and remain is not None:
            self._sat_status_var.set(f"{base}  ·  next handoff in {remain:0.0f} s")
        elif base:
            self._sat_status_var.set(base)

    def _reconnect_gps(self, port):
        save_gps_port(port)
        if self._gps_reader is not None:
            self._gps_reader.stop()
        self._gps_reader = GpsReader(port, GPS_BAUD, self._on_gps_update,
                                     on_raw=self._on_gps_raw)
        self.location_panel.set_gps_connecting(port)

    def _on_gps_update(self, lat, lon, quality, num_sats):
        if lat is not None and quality > 0:
            self._last_gps = {"lat": lat, "lon": lon,
                              "sats": num_sats, "quality": quality}
        self.root.after(0, self.location_panel.set_gps_status,
                        lat, lon, quality, num_sats)

    def _on_gps_raw(self, line):
        # Called from the GPS thread for each NMEA sentence; marshal to the UI thread.
        self.root.after(0, self.location_panel.append_nmea, line)

    def _on_close(self):
        self._logger.close()
        self.root.destroy()

    # ------------------------------------------------------------------
    def _build_ui(self):
        title = tk.Label(self.root, text="  STARLINK  DISH  MONITOR",
                         bg=BG, fg=BLUE, font=F_TITLE,
                         anchor="w", pady=8, padx=12)
        title.pack(fill="x")
        tk.Frame(self.root, bg=BORDER, height=1).pack(fill="x")

        self.status_bar = StatusBar(self.root)

        main = tk.Frame(self.root, bg=BG)
        main.pack(fill="both", expand=True, padx=10, pady=8)
        main.columnconfigure((0, 1, 2, 3), weight=1, uniform="col")
        # Row 1 (Location with its NMEA feed) needs more height than the
        # metric/history rows, so it gets extra weight instead of equal sizing.
        main.rowconfigure(0, weight=3)
        main.rowconfigure(1, weight=4)
        main.rowconfigure(2, weight=3)

        # Row 0 — throughput + latency metrics
        self.card_latency = MetricCard(
            main, "Ping Latency", unit="ms", fmt="{:.1f}",
            low_good=True, warn=80, crit=150, spark_color=TEAL)
        self.card_latency.frame.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)

        self.card_drop = MetricCard(
            main, "Packet Loss", unit="%", fmt="{:.2f}",
            low_good=True, warn=1.0, crit=5.0, spark_color=ORANGE)
        self.card_drop.frame.grid(row=0, column=1, sticky="nsew", padx=4, pady=4)

        self.card_dl = MetricCard(
            main, "Download", unit="Mbps", fmt="{:.1f}",
            spark_color=BLUE)
        self.card_dl.frame.grid(row=0, column=2, sticky="nsew", padx=4, pady=4)

        self.card_ul = MetricCard(
            main, "Upload", unit="Mbps", fmt="{:.1f}",
            spark_color=PURPLE)
        self.card_ul.frame.grid(row=0, column=3, sticky="nsew", padx=4, pady=4)

        # Row 1 — obstruction, location (wide), status.  Dish Info now lives in the
        # detail window, so Location spans two columns and shows full values.
        # (This card was "SNR", but that field is deprecated on the dish - the value
        #  the app showed was actually tilt angle. fraction_obstructed is the real,
        #  useful link-quality metric.)
        self.card_obstr = MetricCard(
            main, "Obstruction", unit="%", fmt="{:.2f}",
            low_good=True, warn=0.5, crit=2.0, spark_color=GREEN)
        self.card_obstr.frame.grid(row=1, column=0, sticky="nsew", padx=4, pady=4)

        self.location_panel = LocationPanel(main, self._open_set_location)
        self.location_panel.frame.grid(row=1, column=1, columnspan=2,
                                       sticky="nsew", padx=4, pady=4)

        self.status_panel = StatusPanel(main)
        self.status_panel.frame.grid(row=1, column=3, sticky="nsew", padx=4, pady=4)

        # Row 2 — throughput history chart
        hist_frame = make_card(main, "Throughput History  (last 20 min)")
        hist_frame.grid(row=2, column=0, columnspan=4, sticky="nsew", padx=4, pady=4)

        # 20-minute mean download/upload — copyable labels overlaid top-right.
        self._avg_dl_var = tk.StringVar(value="↓ --")
        self._avg_ul_var = tk.StringVar(value="↑ -- Mbps")
        avg_hdr = tk.Frame(hist_frame, bg=CARD)
        avg_hdr.place(relx=1.0, x=-10, y=4, anchor="ne")
        tk.Label(avg_hdr, text=f"{BOXCAR_N}-sample avg:", bg=CARD, fg=DIM,
                 font=F_SMALL).pack(side="left")
        copyable_label(avg_hdr, self._avg_dl_var, fg=BLUE, font=F_VAL,
                       width=8).pack(side="left", padx=(4, 4))
        copyable_label(avg_hdr, self._avg_ul_var, fg=PURPLE, font=F_VAL,
                       width=11).pack(side="left")

        self.hist_canvas = tk.Canvas(hist_frame, bg=CARD, highlightthickness=0, height=100)
        self.hist_canvas.pack(fill="both", expand=True, padx=6, pady=4)
        self._dl_history: deque = deque(maxlen=HIST_POINTS)
        self._ul_history: deque = deque(maxlen=HIST_POINTS)
        self.hist_canvas.bind("<Configure>", lambda _: self._draw_history())

    def _build_detail_window(self):
        """Second window: sky position, tilt, sector signal, extended info."""
        self._detail = tk.Toplevel(self.root)
        self._detail.title("Starlink Detail")
        self._detail.configure(bg=BG)
        place_on_screen(self._detail, 1000, 860)
        self._detail.minsize(860, 700)
        # Keep alive with main window
        self._detail.protocol("WM_DELETE_WINDOW",
                               lambda: self._detail.withdraw())

        title = tk.Label(self._detail, text="  STARLINK  DETAIL  VIEW",
                         bg=BG, fg=PURPLE, font=F_TITLE,
                         anchor="w", pady=8, padx=12)
        title.pack(fill="x")
        tk.Frame(self._detail, bg=BORDER, height=1).pack(fill="x")

        main = tk.Frame(self._detail, bg=BG)
        main.pack(fill="both", expand=True, padx=10, pady=8)
        main.columnconfigure((0, 1, 2), weight=1, uniform="col")
        main.rowconfigure((0, 1, 2), weight=1, uniform="row")

        # Row 0: satellite sky map (two cells) + the dish's own obstruction map.
        self._sat_enabled = tk.BooleanVar(value=True)
        self._sat_status_var = tk.StringVar(value="")
        self.sky_map = SkyMapPanel(main, self._sat_enabled,
                                   self._on_toggle_sat, self._sat_status_var)
        self.sky_map.frame.grid(row=0, column=0, columnspan=2,
                                sticky="nsew", padx=4, pady=4)
        self.obstr_map = ObstructionMapPanel(main)
        self.obstr_map.frame.grid(row=0, column=2, sticky="nsew", padx=4, pady=4)

        # Row 1: dish info, extended info, service + (read-only) settings.
        self.info_panel = InfoPanel(main)
        self.info_panel.frame.grid(row=1, column=0, sticky="nsew", padx=4, pady=4)
        self.detail_info = DetailInfoPanel(main)
        self.detail_info.frame.grid(row=1, column=1, sticky="nsew", padx=4, pady=4)
        self.service_panel = DetailInfoPanel(
            main, "Service & Settings",
            keys=["Service", "Data", "Power", "Battery", "Snow melt",
                  "Reboot hour", "Auto-off", "Power save"])
        self.service_panel.frame.grid(row=1, column=2, sticky="nsew", padx=4, pady=4)

        # Row 2: outages the dish reports + subsystem ready states.
        self.outage_panel = OutagePanel(main)
        self.outage_panel.frame.grid(row=2, column=0, columnspan=2,
                                     sticky="nsew", padx=4, pady=4)
        self.ready_panel = ReadyStatesPanel(main)
        self.ready_panel.frame.grid(row=2, column=2, sticky="nsew", padx=4, pady=4)

    # ------------------------------------------------------------------
    def _fetch_location(self):
        try:
            geo = fetch_geolocation()
            lat, lon = geo.get("lat", 0), geo.get("lon", 0)
            def apply():
                self.location_panel.set_ground_station(
                    lat, lon,
                    geo.get("city", "--"),
                    geo.get("regionName", "--"),
                    geo.get("isp", "--"),
                    geo.get("query", "--"),
                )
            self.root.after(0, apply)
        except Exception:
            pass

    def _open_set_location(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("Set Dish Location")
        dlg.configure(bg=BG)
        dlg.resizable(False, False)
        dlg.grab_set()

        pad = dict(padx=12, pady=6)
        tk.Label(dlg, text="Enter your dish coordinates:", bg=BG, fg=TEXT,
                 font=("Consolas", 11, "bold")).grid(
                     row=0, column=0, columnspan=2, sticky="w", **pad)

        fields = [("Latitude  (e.g. 47.6062)", "lat"),
                  ("Longitude (e.g. -122.3321)", "lon"),
                  ("Label     (optional)", "label")]
        entries = {}
        saved_lat, saved_lon, saved_label = load_saved_location()
        prefill = {"lat": str(saved_lat) if saved_lat is not None else "",
                   "lon": str(saved_lon) if saved_lon is not None else "",
                   "label": saved_label or ""}
        for r, (lbl_text, key) in enumerate(fields, start=1):
            tk.Label(dlg, text=lbl_text, bg=BG, fg=DIM,
                     font=("Consolas", 10)).grid(row=r, column=0, sticky="w", **pad)
            var = tk.StringVar(value=prefill[key])
            e = tk.Entry(dlg, textvariable=var, bg=CARD, fg=TEXT,
                         insertbackground=TEXT, font=("Consolas", 11), width=28,
                         relief="flat", highlightthickness=1,
                         highlightbackground=BORDER, highlightcolor=BLUE)
            e.grid(row=r, column=1, sticky="w", **pad)
            entries[key] = var

        err_var = tk.StringVar()
        tk.Label(dlg, textvariable=err_var, bg=BG, fg=RED,
                 font=("Consolas", 9)).grid(row=4, column=0, columnspan=2, **pad)

        def on_save():
            try:
                lat = float(entries["lat"].get().strip())
                lon = float(entries["lon"].get().strip())
            except ValueError:
                err_var.set("Latitude and longitude must be numbers.")
                return
            if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
                err_var.set("Lat must be -90…90, Lon -180…180.")
                return
            label = entries["label"].get().strip()
            save_location(lat, lon, label)
            self.location_panel.set_dish_location(lat, lon, label)
            dlg.destroy()

        btn_frame = tk.Frame(dlg, bg=BG)
        btn_frame.grid(row=5, column=0, columnspan=2, pady=8)
        tk.Button(btn_frame, text="Save", command=on_save,
                  bg=BLUE, fg=BG, font=("Consolas", 11, "bold"),
                  relief="flat", padx=16, pady=4, cursor="hand2").pack(side="left", padx=8)
        tk.Button(btn_frame, text="Cancel", command=dlg.destroy,
                  bg=BORDER, fg=TEXT, font=("Consolas", 11),
                  relief="flat", padx=16, pady=4, cursor="hand2").pack(side="left")

    def _connect(self):
        if self._client is None:
            self._client = StarlinkClient()

    def _poll_loop(self):
        first = True
        while True:
            try:
                self._connect()
                if first:
                    first = False
                    self._refused = set()
                    self._next_map = self._next_diag = 0.0
                    self._next_hist = time.monotonic() + HISTORY_EVERY
                    hist = self._client.get_history()
                    self.root.after(0, self._seed_history, hist)
                    self.root.after(0, self._apply_history_extras, hist)
                    # Check the dish's live schema against PROTO_SRC, once per
                    # connection (a firmware update reboots the dish -> reconnect).
                    self.root.after(0, self.info_panel.set_schema, None)
                    threading.Thread(target=self._check_schema,
                                     args=(self._client,), daemon=True).start()
                status = self._client.get_status()
                self.root.after(0, self._apply_status, status)
                self._maybe_match_satellite()
                self._error_count = 0
            except Exception as e:
                self._error_count += 1
                self._client = None
                first = True  # re-seed on reconnect
                msg = str(e)[:80]
                self.root.after(0, self.status_bar.update, False,
                                f"Error ({self._error_count}): {msg}")
            else:
                self._poll_side_requests()
            # Sky map runs on TLE + GPS, independent of the dish gRPC link, so it
            # keeps moving even while the dish is briefly unreachable. Guarded in its
            # own try so a bad frame here can never kill the poll thread.
            try:
                self._update_sky_map()
            except Exception as e:
                self.root.after(0, self.status_bar.update, True,
                                f"sky map skipped: {str(e)[:60]}")
            time.sleep(POLL_INTERVAL)

    def _check_schema(self, client):
        """Background thread: compare PROTO_SRC with the dish's live schema."""
        try:
            result = verify_schema(client)
        except Exception as e:                      # never let the check kill a thread
            result = ("na", f"check failed: {str(e)[:50]}")
        if result[0] == "bad":
            print("Schema check: fields moved on this firmware:\n  " +
                  "\n  ".join(result[1]))
        self.root.after(0, self.info_panel.set_schema, result)

    def _poll_side_requests(self):
        """Poll thread, after a good status poll: the slower requests, each on its
        own clock and each guarded, so none can stall or break the status poll.
        A request the dish refuses is not asked again until the next reconnect."""
        now = time.monotonic()
        jobs = (("history", "_next_hist", HISTORY_EVERY,
                 lambda: self._client.get_history(), self._apply_history_extras,
                 None),
                ("map", "_next_map", MAP_EVERY,
                 lambda: self._client.get_obstruction_map(), self.obstr_map.update,
                 lambda why: self.obstr_map.set_unavailable(
                     f"This dish does not share its obstruction map ({why})")),
                ("diag", "_next_diag", DIAG_EVERY,
                 lambda: self._client.get_diagnostics(), self._apply_diagnostics,
                 lambda why: self.info_panel.set("Self-test", f"n/a ({why})", DIM)))
        for key, attr, every, fetch, apply, on_refused in jobs:
            if key in self._refused or now < getattr(self, attr):
                continue
            setattr(self, attr, now + every)
            try:
                resp = fetch()
            except Exception as e:
                if is_refusal(e):
                    self._refused.add(key)
                    if on_refused:
                        why = e.code().name.lower().replace("_", " ")
                        self.root.after(0, on_refused, why)
                # any other error: the status poll will notice a dead link; retry
                # this one on its normal clock.
                continue
            self.root.after(0, apply, resp)

    def _apply_history_extras(self, h):
        """UI thread: power draw and the outage list from a get_history reply."""
        power = ring_ordered(h.power_in, h.current)
        self._power_w = power[-1] if power else None
        self.outage_panel.update(h.outages)

    def _apply_diagnostics(self, d):
        result = enum_name(d, "hardware_self_test")
        if result == "PASSED":
            self.info_panel.set("Self-test", "passed", GREEN)
        elif result == "FAILED":
            fd = d.DESCRIPTOR.fields_by_name["hardware_self_test_codes"].enum_type
            codes = [fd.values_by_number[c].name if c in fd.values_by_number else str(c)
                     for c in d.hardware_self_test_codes]
            self.info_panel.set("Self-test",
                                "FAILED: " + (", ".join(codes) or "no code"), RED)
        else:
            self.info_panel.set("Self-test", "no result yet", DIM)

    def _seed_history(self, h):
        """Pre-populate sparklines from the dish's onboard history ring buffers
        (1 Hz, ~15 min). ring_ordered() puts them oldest -> newest and drops the
        unwritten tail after a recent boot; reading the raw arrays in index order
        (as before) scrambled the sparklines once the buffer had wrapped.

        Only drop/latency/throughput are seeded. power_in (watts) feeds the Power
        row via _apply_history_extras instead.
        """
        cur = h.current
        dl  = [v / 1e6 for v in ring_ordered(h.downlink_throughput_bps, cur)]
        ul  = [v / 1e6 for v in ring_ordered(h.uplink_throughput_bps, cur)]
        lat = ring_ordered(h.pop_ping_latency_ms, cur)
        drop = [v * 100 for v in ring_ordered(h.pop_ping_drop_rate, cur)]

        for v in lat:  self.card_latency.spark.push(v)
        for v in drop: self.card_drop.spark.push(v)
        for v in dl:   self.card_dl.spark.push(v)
        for v in ul:   self.card_ul.spark.push(v)

        # Seeded data is 1 Hz; live polls are every POLL_INTERVAL seconds.
        # Downsample so each stored point represents the same time step as live data,
        # keeping the X-axis scale consistent and the 20-min window accurate.
        self._dl_history.extend(dl[::POLL_INTERVAL])
        self._ul_history.extend(ul[::POLL_INTERVAL])
        self._draw_history()

    # Alert flags (DishAlerts field names) by how loudly to show them. Anything not
    # listed is a warning (yellow); these are informational (blue) or serious (red).
    _ALERT_INFO = {"is_heating", "is_power_save_idle", "install_pending"}
    _ALERT_SEVERE = {"thermal_shutdown", "motors_stuck", "dish_water_detected",
                     "router_water_detected", "no_ethernet_link"}

    def _collect_alerts(self, s):
        """[(text, severity)] for everything the dish says is wrong or unusual:
        active alert flags, a current outage, a service disablement, rate limits,
        persistently low signal, moving fast, stow. Severity: 0 info, 1 warn, 2 bad."""
        out = []
        for fd in s.alerts.DESCRIPTOR.fields:
            if getattr(s.alerts, fd.name):
                sev = (0 if fd.name in self._ALERT_INFO else
                       2 if fd.name in self._ALERT_SEVERE else 1)
                out.append((fd.name.replace("_", " "), sev))
        if s.HasField("outage"):
            out.append(("outage: " + enum_name(s.outage, "cause").replace("_", " ").lower(), 2))
        code = enum_name(s, "disablement_code")
        if code not in ("OKAY", "UNKNOWN_STATE"):
            out.append(("service: " + code.replace("_", " ").lower(), 2))
        for field, label in (("dl_bandwidth_restricted_reason", "download"),
                             ("ul_bandwidth_restricted_reason", "upload")):
            why = enum_name(s, field)
            if why not in ("NO_LIMIT", "UNKNOWN"):
                out.append((f"{label} limited: {why.replace('_', ' ').lower()}", 1))
        if s.is_snr_persistently_low:
            out.append(("signal persistently low", 1))
        if s.is_moving_fast_persisted:
            out.append(("moving fast", 1))
        if s.stow_requested:
            out.append(("stow requested", 0))
        return out

    @staticmethod
    def _describe_update(s):
        """'idle', 'fetching 86%', 'reboot required (ready)', ... from the update stats."""
        st = s.software_update_stats
        state = enum_name(st, "software_update_state")
        if state == "SOFTWARE_UPDATE_STATE_UNKNOWN":
            state = enum_name(s, "software_update_state")
        text = state.replace("SOFTWARE_UPDATE_STATE_", "").replace("_", " ").lower()
        p = st.software_update_progress
        if state in ("FETCHING", "PRE_CHECK", "WRITING", "POST_CHECK") and 0 < p < 1:
            text += f" {p * 100:.0f}%"
        if state == "REBOOT_REQUIRED" or st.update_requires_reboot:
            if s.swupdate_reboot_ready:
                text += " · reboot ready"
            elif s.seconds_until_swupdate_reboot_possible > 0:
                text += f" · reboot in {s.seconds_until_swupdate_reboot_possible // 60} min"
        color = (ORANGE if state == "FAULTED" else
                 YELLOW if state not in ("IDLE", "SOFTWARE_UPDATE_STATE_UNKNOWN", "DISABLED")
                 else GREEN)
        return text, color

    def _apply_status(self, s):
        dl = s.downlink_throughput_bps / 1e6
        ul = s.uplink_throughput_bps / 1e6
        el = s.boresight_elevation_deg
        az = s.boresight_azimuth_deg          # dish sends -180..180
        az360 = az % 360.0
        self._last_boresight = (el, az)   # consumed by optional TLE sat matcher

        obstr = s.obstruction_stats
        frac_obstr = obstr.fraction_obstructed * 100.0        # -> percent
        obstructed = obstr.currently_obstructed
        snr_ok = s.is_snr_above_noise_floor
        gps = s.gps_stats
        al = s.alignment_stats
        self._fixed_panel = enum_name(al, "has_actuators") == "HAS_ACTUATORS_NO"
        link_up = s.pop_ping_latency_ms > 0 and s.pop_ping_drop_rate < 1.0

        # Main window metrics
        self.card_latency.update(s.pop_ping_latency_ms)
        self.card_drop.update(s.pop_ping_drop_rate * 100)
        self.card_dl.update(dl)
        self.card_ul.update(ul)
        self.card_obstr.update(frac_obstr)

        di = s.device_info
        ds = s.device_state
        uptime_h = ds.uptime_s // 3600
        uptime_m = (ds.uptime_s % 3600) // 60
        self.info_panel.set("ID", di.id)
        self.info_panel.set("Hardware", di.hardware_version)
        self.info_panel.set_firmware(di.software_version, KNOWN_FIRMWARE)
        self.info_panel.set("Uptime", f"{uptime_h}h {uptime_m}m · boot #{di.bootcount}")
        sw_text, sw_color = self._describe_update(s)
        self.info_panel.set("Update", sw_text, sw_color)
        self._cum_dl_gb += dl * POLL_INTERVAL / 8 / 1e3  # Mbps × s → MB → GB
        self._cum_ul_gb += ul * POLL_INTERVAL / 8 / 1e3
        cum_total = self._cum_dl_gb + self._cum_ul_gb
        if cum_total < 1.0:
            usage_str = f"↓{self._cum_dl_gb*1e3:.0f} ↑{self._cum_ul_gb*1e3:.0f} MB"
        else:
            usage_str = f"↓{self._cum_dl_gb:.2f} ↑{self._cum_ul_gb:.2f} GB"
        self.info_panel.set("Usage", usage_str)

        # Tilt: the dish's own measurement. (The old formula from the orientation
        # quaternion, acos(w²-x²-y²+z²), gave the angle to straight DOWN, i.e.
        # 180 - tilt: the panel normal is the dish's +Z axis, which points up.)
        tilt = al.tilt_angle_deg
        self.info_panel.set("Tilt", f"{tilt:.1f}° from vertical")

        # Pointing vs the dish's own preferred direction (desired_boresight_*).
        daz, dele = al.desired_boresight_azimuth_deg, al.desired_boresight_elevation_deg
        point_err = None
        if daz or dele:
            point_err = angle_between(az, el, daz, dele)
            pt_color = GREEN if point_err < 10 else YELLOW
            self.status_panel.set("Pointing", f"{point_err:.0f}° off target", pt_color)
            # For a fixed panel, say what to change: which way to face, and the
            # tilt to set (a panel's tilt from vertical = 90 - its elevation).
            hint = []
            if self._fixed_panel and point_err >= 3:
                if abs((daz - az + 540.0) % 360.0 - 180.0) >= 3:
                    hint.append(f"face {daz % 360:.0f}°")
                if abs(dele - el) >= 3:
                    hint.append(f"tilt {90 - dele:.0f}°")
            self.detail_info.set("Pointing", f"{point_err:.0f}°: " + " ".join(hint)
                                 if hint else f"{point_err:.0f}° off", pt_color)
            self.detail_info.set("Desired", f"{daz % 360:.1f}° az · {dele:.1f}° el")
        else:
            self.status_panel.set("Pointing", "--", DIM)
            self.detail_info.set("Pointing", "--", DIM)
            self.detail_info.set("Desired", "--", DIM)

        # Status panel — obstruction, signal, alerts, pointing, power, GPS, link.
        self.status_panel.set("Obstructed", "Yes" if obstructed else "No",
                              RED if obstructed else GREEN)
        ob_color = GREEN if frac_obstr < 0.5 else (YELLOW if frac_obstr < 2 else RED)
        self.status_panel.set("Obstruction", f"{frac_obstr:.2f}%", ob_color)
        sq = s.signal_quality
        if not snr_ok:
            sig_text, sig_color = "below floor", RED
        elif s.is_snr_persistently_low:
            sig_text, sig_color = "persistently low", YELLOW
        else:
            sig_text, sig_color = "above floor", GREEN
        sig_text = f"{sq * 100:.0f}% · {sig_text}" if sq > 0 else sig_text
        self.status_panel.set("Signal", sig_text, sig_color)
        alerts = self._collect_alerts(s)
        if alerts:
            worst = max(sev for _, sev in alerts)
            self.status_panel.set("Alerts", ", ".join(t for t, _ in alerts),
                                  (BLUE, YELLOW, RED)[worst])
        else:
            self.status_panel.set("Alerts", "none", GREEN)
        self.status_panel.set("Boresight", f"{az360:.0f}° az · {el:.0f}° el")
        ps = s.power_source_stats
        if self._power_w is not None:
            self.status_panel.set("Power", f"{self._power_w:.1f} W")
        else:
            self.status_panel.set("Power", "--", DIM)
        self.status_panel.set("GPS Fix",
                              f"{gps.gps_sats} sats" if gps.gps_valid else "no fix",
                              GREEN if gps.gps_valid else RED)
        self.status_panel.set("Ethernet", f"{s.eth_speed_mbps} Mbps")
        self.status_panel.set("Uptime", f"{uptime_h}h {uptime_m}m")
        self.status_panel.set("Firmware", di.software_version)

        self._dl_history.append(dl)
        self._ul_history.append(ul)
        self._draw_history()

        self.ready_panel.update(s.ready_states, link_up)

        # Extended info panel — GPS fix, mount, pointing, attitude.
        self.detail_info.set("Country", di.country_code)
        self.detail_info.set("GPS", f"fix · {gps.gps_sats} sats" if gps.gps_valid
                             else f"no fix · {gps.gps_sats} sats",
                             GREEN if gps.gps_valid else RED)
        mount = enum_name(al, "has_actuators")
        self.detail_info.set("Mount", {"HAS_ACTUATORS_NO": "fixed (no motors)",
                                       "HAS_ACTUATORS_YES": "motorized"}.get(mount, "--"))
        self.detail_info.set("Boresight", f"{az360:.1f}° az · {el:.1f}° el")
        self.detail_info.set("Attitude ±", f"{al.attitude_uncertainty_deg:.2f}°")
        routers = list(s.connected_routers)
        if routers:
            self.detail_info.set("Router", routers[0])

        # Service & settings (read-only; the dashboard never changes the dish).
        sp = self.service_panel
        cos = enum_name(s, "class_of_service").replace("UNKNOWN_USER_CLASS_OF_SERVICE", "--")
        sp.set("Service", f"{cos.lower().replace('_', ' ')} · "
                          f"{enum_name(s, 'mobility_class').lower()}")
        limits = [f"{d} {enum_name(s, f).replace('_', ' ').lower()}"
                  for d, f in (("dl", "dl_bandwidth_restricted_reason"),
                               ("ul", "ul_bandwidth_restricted_reason"))
                  if enum_name(s, f) not in ("NO_LIMIT", "UNKNOWN")]
        sp.set("Data", ("metered" if s.treat_as_metered else "unmetered") + " · " +
               (", ".join(limits) if limits else "no limit"),
               YELLOW if limits else None)
        src = enum_name(ps, "power_source")
        src_txt = {"usbc": "USB-C", "battery": "battery",
                   "usbc_and_battery": "USB-C+batt"}.get(src, "")
        pw = f"{self._power_w:.1f} W" if self._power_w is not None else "--"
        if ps.usbc_stats.power_w > 0:
            pw += f" · USB-C {ps.usbc_stats.power_w:.0f}/{ps.usbc_stats.max_power_w:.0f} W"
        elif src_txt:
            pw += f" · {src_txt}"
        sp.set("Power", pw)
        b = ps.battery_stats
        if b.battery_attached:
            batt = f"{b.state_of_charge}%"
            batt += " charging" if b.is_charging else (
                f" · {b.time_to_empty_minutes} min left" if b.time_to_empty_minutes else "")
            sp.set("Battery", batt, GREEN if b.state_of_charge >= 30 else YELLOW)
        else:
            sp.set("Battery", "none", DIM)
        cfg = s.config
        sp.set("Snow melt", enum_name(cfg, "snow_melt_mode").replace("_", " ").lower())
        sp.set("Reboot hour", f"{cfg.swupdate_reboot_hour:02d}:00 dish time" +
               (" · 3-day deferral" if cfg.swupdate_three_day_deferral_enabled else ""))
        offs = []
        if cfg.no_burst_auto_off_enabled:
            offs.append(f"no signal {cfg.no_burst_auto_off_timeout_seconds // 60} min")
        if cfg.loss_of_ext_power_auto_off_enabled:
            offs.append(f"power loss "
                        f"{cfg.loss_of_ext_power_auto_off_timeout_seconds // 60} min")
        sp.set("Auto-off", " · ".join(offs) if offs else "off")
        if cfg.power_save_mode:
            start = cfg.power_save_start_minutes
            sp.set("Power save", f"{start // 60:02d}:{start % 60:02d} for "
                                 f"{cfg.power_save_duration_minutes} min")
        else:
            sp.set("Power save", "off")

        self.status_bar.update(True,
            f"dl {dl:.1f} Mbps  ul {ul:.1f} Mbps  "
            f"latency {s.pop_ping_latency_ms:.0f} ms  "
            f"loss {s.pop_ping_drop_rate*100:.2f}%  "
            f"obstr {frac_obstr:.2f}%")

        # --- Data logging ---
        gps_nmea = self._last_gps
        self._logger.log({
            "timestamp_utc":       datetime.datetime.now(datetime.timezone.utc)
                                   .strftime("%Y-%m-%dT%H:%M:%SZ"),
            "dl_mbps":             f"{dl:.3f}",
            "ul_mbps":             f"{ul:.3f}",
            "latency_ms":          f"{s.pop_ping_latency_ms:.1f}",
            "drop_pct":            f"{s.pop_ping_drop_rate * 100:.4f}",
            "obstruction_pct":     f"{frac_obstr:.4f}",
            "currently_obstructed": 1 if obstructed else 0,
            "boresight_el_deg":    f"{el:.2f}",
            "boresight_az_deg":    f"{az:.2f}",      # raw, as the dish sends it
            "tilt_deg":            f"{tilt:.2f}",
            "snr_above_noise_floor": 1 if snr_ok else 0,
            "eth_mbps":            s.eth_speed_mbps,
            "uptime_s":            s.device_state.uptime_s,
            "dish_gps_valid":      1 if gps.gps_valid else 0,
            "dish_gps_sats":       gps.gps_sats,
            "attitude_uncertainty_deg": f"{al.attitude_uncertainty_deg:.4f}",
            "desired_el_deg":      f"{al.desired_boresight_elevation_deg:.2f}",
            "desired_az_deg":      f"{al.desired_boresight_azimuth_deg:.2f}",
            "gps_lat":             f"{gps_nmea['lat']:.6f}" if gps_nmea.get("lat") else "",
            "gps_lon":             f"{gps_nmea['lon']:.6f}" if gps_nmea.get("lon") else "",
            "gps_sats":            gps_nmea.get("sats", ""),
            "gps_quality":         gps_nmea.get("quality", ""),
            "firmware":            di.software_version,
            "country":             di.country_code,
            "cum_dl_gb":           f"{self._cum_dl_gb:.6f}",
            "cum_ul_gb":           f"{self._cum_ul_gb:.6f}",
            "likely_sat":          self._last_sat_name,
            "likely_sat_sep_deg":  self._last_sat_sep,
            "signal_quality":      f"{sq:.3f}",
            "power_w":             f"{self._power_w:.2f}" if self._power_w is not None else "",
            "pointing_err_deg":    f"{point_err:.2f}" if point_err is not None else "",
            "alerts":              ";".join(t for t, _ in alerts),
            "outage":              enum_name(s.outage, "cause") if s.HasField("outage") else "",
            "sw_update":           sw_text,
        })

    def _draw_history(self):
        c = self.hist_canvas
        c.delete("all")
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 4 or h < 4:
            return

        all_vals = list(self._dl_history) + list(self._ul_history)
        lo = 0
        hi = max(all_vals) if all_vals else 1
        if hi == lo:
            hi = lo + 1
        ticks = _nice_ticks(lo, hi, n=4)

        LMARGIN = 48
        TOP = 22     # space for legend
        BOTTOM = 16  # space for X-axis labels
        plot_w = w - LMARGIN - 6
        plot_h = h - TOP - BOTTOM

        def to_y(v):
            return (h - BOTTOM) - (v - lo) / (hi - lo) * plot_h

        def to_x(i, n):
            return LMARGIN + i * plot_w / max(n - 1, 1)

        # Y gridlines + labels
        for tick in ticks:
            y = to_y(tick)
            c.create_line(LMARGIN, y, w - 6, y, fill=BORDER, dash=(2, 4))
            c.create_text(LMARGIN - 4, y, text=f"{tick:.1f}",
                          fill=TEXT, font=F_TINY, anchor="e")

        # Axes
        c.create_line(LMARGIN, TOP, LMARGIN, h - BOTTOM, fill=BORDER)
        c.create_line(LMARGIN, h - BOTTOM, w - 6, h - BOTTOM, fill=BORDER)

        # "Mbps" axis title
        c.create_text(LMARGIN - 4, TOP - 6, text="Mbps",
                      fill=DIM, font=F_TINY, anchor="e")

        # X-axis time labels — each stored point is POLL_INTERVAL seconds apart;
        # cap at HIST_POINTS * POLL_INTERVAL so the scale never exceeds 20 min.
        n_pts = max(len(self._dl_history), len(self._ul_history))
        total_s = min(n_pts * POLL_INTERVAL, HIST_POINTS * POLL_INTERVAL)
        for frac, anchor in ((0.0, "w"), (0.25, "center"), (0.5, "center"),
                              (0.75, "center"), (1.0, "e")):
            age_s = total_s * (1.0 - frac)
            if age_s == 0:
                label = "now"
            elif age_s < 60:
                label = f"-{int(age_s)}s"
            else:
                label = f"-{int(age_s/60)}m{int(age_s%60):02d}s"
            x = LMARGIN + frac * plot_w
            c.create_line(x, h - BOTTOM, x, h - BOTTOM + 3, fill=BORDER)
            c.create_text(x, h - BOTTOM + 5, text=label, fill=TEXT,
                          font=F_TINY, anchor="n")

        def draw_series(data, color):
            if len(data) < 2:
                return
            vals = list(data)
            xs = [to_x(i, len(vals)) for i in range(len(vals))]
            ys = [to_y(v) for v in vals]
            pts = []
            for x, y in zip(xs, ys):
                pts += [x, y]
            c.create_line(*pts, fill=color, width=2, smooth=True)

        draw_series(self._dl_history, BLUE)
        draw_series(self._ul_history, PURPLE)

        # Legend
        lx = LMARGIN + 8
        c.create_rectangle(lx, 6, lx+10, 16, fill=BLUE, outline="")
        c.create_text(lx + 14, 11, text="Download", fill=TEXT,
                      font=("Consolas", 9), anchor="w")
        c.create_rectangle(lx + 90, 6, lx + 100, 16, fill=PURPLE, outline="")
        c.create_text(lx + 104, 11, text="Upload", fill=TEXT,
                      font=("Consolas", 9), anchor="w")

        # Moving boxcar mean over the most recent BOXCAR_N samples
        if self._dl_history or self._ul_history:
            dl_box = list(self._dl_history)[-BOXCAR_N:]
            ul_box = list(self._ul_history)[-BOXCAR_N:]
            dl_mean = sum(dl_box) / len(dl_box) if dl_box else 0.0
            ul_mean = sum(ul_box) / len(ul_box) if ul_box else 0.0
            self._avg_dl_var.set(f"↓ {dl_mean:.1f}")
            self._avg_ul_var.set(f"↑ {ul_mean:.1f} Mbps")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def _setup_crash_logging(root):
    """Make the dashboard survivable and self-diagnosing: log any UI-callback
    exception (and any hard crash) to data/crash.log and keep running, rather
    than letting a single bad frame take the whole app down."""
    import faulthandler, traceback
    log_path = APP_DIR / "data" / "crash.log"
    try:
        log_path.parent.mkdir(exist_ok=True)
        fh = open(log_path, "a", buffering=1, encoding="utf-8")
    except Exception:
        return
    fh.write(f"\n=== session start {datetime.datetime.now().isoformat()} ===\n")
    try:
        faulthandler.enable(file=fh)          # C-level trace on segfault/abort
    except Exception:
        pass

    def _report(exc, val, tb):
        fh.write(f"\n--- UI callback exception {datetime.datetime.now().isoformat()} ---\n")
        traceback.print_exception(exc, val, tb, file=fh)
        fh.flush()
        try:
            traceback.print_exception(exc, val, tb)   # also to stderr if present
        except Exception:
            pass
    # tkinter calls this for exceptions raised inside callbacks; default behavior
    # already continues, but we route it to a persistent log we can inspect later.
    root.report_callback_exception = _report


def set_app_icon(root):
    """Give every window the app icon (assets/, drawn by assets/make_icon.py).
    `default=` makes it the icon of each Toplevel created later too, so the detail
    window gets it. A missing file only leaves Tk's default icon."""
    base = _bundle_base() / "assets"
    try:
        if sys.platform.startswith("win"):
            root.iconbitmap(default=str(base / "starlink_monitor.ico"))
        else:
            img = tk.PhotoImage(file=str(base / "starlink_monitor.png"))
            root.iconphoto(True, img)
            root._app_icon = img          # keep a reference, or Tk drops the image
    except Exception as e:
        print(f"App icon not set: {e}")


def main():
    # A --windowed frozen build has no console: sys.stdout/stderr are None, and the
    # startup print()s below would crash before the UI appears. Route them to a log
    # next to the .exe so nothing is lost and startup stays diagnosable.
    if FROZEN and (sys.stdout is None or sys.stderr is None):
        try:
            (APP_DIR / "data").mkdir(parents=True, exist_ok=True)
            _cl = open(APP_DIR / "data" / "console.log", "a", buffering=1, encoding="utf-8")
            _cl.write(f"\n=== launch {datetime.datetime.now().isoformat()} ===\n")
        except Exception:
            import io
            _cl = io.StringIO()
        if sys.stdout is None: sys.stdout = _cl
        if sys.stderr is None: sys.stderr = _cl
    print("Loading bundled protobuf..." if FROZEN
          else "Compiling Starlink protobuf definitions...")
    try:
        ensure_proto_compiled()
        print("OK")
    except Exception as e:
        print(f"Failed to compile proto: {e}")
        sys.exit(1)

    if sys.platform.startswith("win"):
        # Own taskbar group, so the taskbar shows the app icon rather than
        # python.exe's when run from source. Must precede the first window.
        try:
            from ctypes import windll
            windll.shell32.SetCurrentProcessExplicitAppUserModelID("StarlinkMonitor")
        except Exception:
            pass
    root = tk.Tk()
    _setup_crash_logging(root)
    set_app_icon(root)

    # Dark title bar on Windows — must run after mainloop starts so the HWND exists
    def _apply_dark_titlebar():
        try:
            from ctypes import windll, byref, sizeof, c_int
            hwnd = windll.user32.GetParent(root.winfo_id())
            windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 20, byref(c_int(1)), sizeof(c_int))
        except Exception:
            pass
    root.after(50, _apply_dark_titlebar)

    app = Dashboard(root)
    root.protocol("WM_DELETE_WINDOW", app._on_close)
    root.mainloop()


if __name__ == "__main__":
    main()
