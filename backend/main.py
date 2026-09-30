from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pathlib import Path
from datetime import datetime
from threading import Thread, Lock
import io
import re
import time

from pyrtcm import RTCMReader, RTCM_DATA_FIELDS, datadesc

from backend.ntrip_client import NTRIPClient


app = FastAPI(title="RTCM Dashboard API", version="2.0")


# =========================================================
# CORS
# =========================================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# =========================================================
# PATHS
# =========================================================

BASE_DIR = Path(__file__).resolve().parent
RECORDINGS_DIR = BASE_DIR / "recordings"
RECORDINGS_DIR.mkdir(exist_ok=True)

RECORDING_FILE = RECORDINGS_DIR / "rtcm_test_2026-09-22.bin"


# =========================================================
# RTCM MESSAGE DESCRIPTIONS
# =========================================================

MESSAGE_DESCRIPTIONS = {
    1005: "Stationary RTK reference station — ARP coordinates",
    1006: "Stationary RTK reference station — ARP with antenna height",
    1007: "Antenna descriptor",
    1008: "Antenna descriptor and serial number",
    1019: "GPS broadcast ephemeris",
    1020: "GLONASS broadcast ephemeris",
    1029: "Unicode text string",
    1032: "GLONASS network RTK residuals",
    1033: "Receiver and antenna descriptor",
    1042: "BeiDou broadcast ephemeris",
    1044: "QZSS broadcast ephemeris",
    1046: "Galileo broadcast ephemeris",

    1071: "GPS MSM1 observation",
    1072: "GPS MSM2 observation",
    1073: "GPS MSM3 observation",
    1074: "GPS MSM4 observation",
    1075: "GPS MSM5 observation",
    1076: "GPS MSM6 observation",
    1077: "GPS MSM7 observation",

    1081: "GLONASS MSM1 observation",
    1082: "GLONASS MSM2 observation",
    1083: "GLONASS MSM3 observation",
    1084: "GLONASS MSM4 observation",
    1085: "GLONASS MSM5 observation",
    1086: "GLONASS MSM6 observation",
    1087: "GLONASS MSM7 observation",

    1091: "Galileo MSM1 observation",
    1092: "Galileo MSM2 observation",
    1093: "Galileo MSM3 observation",
    1094: "Galileo MSM4 observation",
    1095: "Galileo MSM5 observation",
    1096: "Galileo MSM6 observation",
    1097: "Galileo MSM7 observation",

    1121: "BeiDou MSM1 observation",
    1122: "BeiDou MSM2 observation",
    1123: "BeiDou MSM3 observation",
    1124: "BeiDou MSM4 observation",
    1125: "BeiDou MSM5 observation",
    1126: "BeiDou MSM6 observation",
    1127: "BeiDou MSM7 observation",
}


# =========================================================
# VERIFIED FIELD NAMES
# =========================================================

VERIFIED_NAMES = {
    "DF001_7": "Reserved Field",
    "DF002": "Message Number",
    "DF003": "Reference Station ID",
    "DF004": "GNSS Epoch Time",
    "DF393": "MSM Multiple Message Indicator",
    "DF409": "Issue of Data Station",
    "DF411": "Clock Steering Indicator",
    "DF412": "External Clock Indicator",
    "DF417": "GNSS Smoothing Type Indicator",
    "DF418": "GNSS Smoothing Interval",
    "DF420": "Half-cycle Ambiguity Indicator",
    "DF394": "GNSS Satellite Mask",
    "DF395": "GNSS Signal Mask",
    "DF396": "GNSS Cell Mask",
    "NSat": "Number of Satellites",
    "NSig": "Number of Signals",
    "NCell": "Number of Cells",
    "PRN": "GNSS Satellite PRN",
    "ExtSatInfo": "Extended Satellite Information",
    "DF397": "GNSS Satellite Rough Range",
    "DF398": "GNSS Satellite Rough Range Modulo 1 ms",
    "DF399": "GNSS Satellite Rough Phase Range Rate",
    "CELLPRN": "GNSS Satellite PRN",
    "CELLSIG": "GNSS Signal ID",
    "DF400": "GNSS Signal Fine Pseudorange",
    "DF401": "GNSS Signal Fine Phase Range",
    "DF402": "GNSS Phase Range Lock",
    "DF403": "GNSS Signal CNR",
    "DF404": "GNSS Signal Fine Phase Range Rate",
}


# =========================================================
# FIELD HELPERS
# =========================================================

def clean_name(name):
    if not name:
        return "Unknown Field"

    name = str(name).strip()

    replacements = {
        "GNSSSatellite": "GNSS Satellite",
        "GNSSSignal": "GNSS Signal",
        "SatellitePRN": "Satellite PRN",
        "SignalID": "Signal ID",
        "PhaseRange": "Phase Range",
        "RoughRange": "Rough Range",
        "Cellmask": "Cell Mask",
        "CellMask": "Cell Mask",
        "SatelliteInformation": "Satellite Information",
        "ExtendedSatelliteInformation": "Extended Satellite Information",
        "Multiplemessage": "Multiple Message",
        "MultipleMessage": "Multiple Message",
        "FinePseudorange": "Fine Pseudorange",
        "FinePhaseRange": "Fine Phase Range",
        "FinePhaseRangeRate": "Fine Phase Range Rate",
        "PhaseRangeLock": "Phase Range Lock",
    }

    for old, new in replacements.items():
        name = name.replace(old, new)

    name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
    name = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", name)
    name = re.sub(r"\s+", " ", name).strip()

    return name


def get_pyrtcm_description(field_name):
    field_name = str(field_name)

    try:
        definition = RTCM_DATA_FIELDS.get(field_name)

        if definition:
            if isinstance(definition, (list, tuple)):
                parts = []

                for item in definition:
                    if isinstance(item, str):
                        item = item.strip()
                        if item:
                            parts.append(item)

                    elif isinstance(item, (list, tuple)):
                        for subitem in item:
                            if isinstance(subitem, str):
                                subitem = subitem.strip()
                                if subitem:
                                    parts.append(subitem)

                ignored = {
                    "UINT", "INT", "BIT", "STR",
                    "CHAR", "FLOAT", "BOOL", "BYTES"
                }

                candidates = [
                    item for item in parts
                    if item.upper() not in ignored
                    and not item.isdigit()
                ]

                if candidates:
                    candidates.sort(key=len, reverse=True)
                    return clean_name(candidates[0])

            elif isinstance(definition, str):
                definition = definition.strip()

                if (
                    definition
                    and definition.upper() not in {
                        "UINT", "INT", "BIT", "STR",
                        "CHAR", "FLOAT", "BOOL", "BYTES"
                    }
                    and not definition.isdigit()
                ):
                    return clean_name(definition)

    except Exception:
        pass

    try:
        result = datadesc(field_name)

        if result:
            result = str(result).strip()

            if (
                result
                and result.upper() not in {
                    "UINT", "INT", "BIT", "STR",
                    "CHAR", "FLOAT", "BOOL", "BYTES"
                }
                and not result.isdigit()
            ):
                return clean_name(result)

    except Exception:
        pass

    return None


def resolve_field_name(field_name):
    field_name = str(field_name)

    if field_name in VERIFIED_NAMES:
        return VERIFIED_NAMES[field_name]

    base_name = re.sub(r"_\d+$", "", field_name)

    if base_name in VERIFIED_NAMES:
        return VERIFIED_NAMES[base_name]

    description = get_pyrtcm_description(field_name)

    if description:
        return description

    if base_name != field_name:
        description = get_pyrtcm_description(base_name)

        if description:
            return description

    return clean_name(field_name)


def make_json_safe(value):
    if value is None:
        return None

    if isinstance(value, bytes):
        return value.hex().upper()

    if isinstance(value, (str, int, float, bool)):
        return value

    if isinstance(value, (list, tuple)):
        return [make_json_safe(item) for item in value]

    if isinstance(value, dict):
        return {
            str(key): make_json_safe(item)
            for key, item in value.items()
        }

    return str(value)


def get_field_metadata(field_name):
    base_name = re.sub(r"_\d+$", "", str(field_name))

    definition = (
        RTCM_DATA_FIELDS.get(str(field_name))
        or RTCM_DATA_FIELDS.get(base_name)
    )

    result = {
        "type": None,
        "bits": None,
        "scale": None,
        "unit": "—"
    }

    if isinstance(definition, (list, tuple)):
        if len(definition) > 0:
            result["type"] = definition[0]

        if len(definition) > 1:
            result["bits"] = definition[1]

        if len(definition) > 2:
            result["scale"] = definition[2]

    name = resolve_field_name(field_name).lower()

    if any(x in name for x in [
        "pseudorange",
        "phase range",
        "range-rate",
        "rough range",
        "antenna height",
        "ecef x",
        "ecef y",
        "ecef z",
    ]):
        result["unit"] = "m"

    elif any(x in name for x in [
        "cnr",
        "carrier-to-noise"
    ]):
        result["unit"] = "dB-Hz"

    elif any(x in name for x in [
        "idot",
        "omega dot",
        "omegadot"
    ]):
        result["unit"] = "rad/s"

    elif any(x in name for x in [
        "inclination",
        "argument of perigee",
        "mean anomaly",
        "longitude of ascending node"
    ]):
        result["unit"] = "rad"

    elif "semi-major axis" in name:
        result["unit"] = "m"

    elif "frequency" in name:
        result["unit"] = "Hz"

    elif "time" in name or "epoch" in name:
        result["unit"] = "s"

    return result


# =========================================================
# RTCM CORE
# =========================================================

def crc24q(data):
    crc = 0

    for byte in data:
        crc ^= byte << 16

        for _ in range(8):
            crc <<= 1

            if crc & 0x1000000:
                crc ^= 0x1864CFB

            crc &= 0xFFFFFF

    return crc


def check_crc(frame):
    if len(frame) < 6:
        return False

    received_crc = int.from_bytes(frame[-3:], "big")
    calculated_crc = crc24q(frame[:-3])

    return received_crc == calculated_crc


def get_message_type(frame):
    if len(frame) < 6:
        return None

    payload = frame[3:-3]

    if len(payload) < 2:
        return None

    return (payload[0] << 4) | (payload[1] >> 4)


def extract_frames(buffer):
    frames = []
    position = 0

    while True:
        start = buffer.find(b"\xD3", position)

        if start == -1:
            return frames, buffer[-2:]

        if len(buffer) - start < 3:
            return frames, buffer[start:]

        payload_length = (
            ((buffer[start + 1] & 0x03) << 8)
            | buffer[start + 2]
        )

        frame_length = 3 + payload_length + 3

        if len(buffer) - start < frame_length:
            return frames, buffer[start:]

        frame = buffer[start:start + frame_length]

        if check_crc(frame):
            frames.append(frame)

        position = start + frame_length


def decode_frame(frame):
    try:
        stream = io.BytesIO(frame)

        reader = RTCMReader(
            stream,
            validate=1,
            quitonerror=1,
            labelmsm=1,
            parsed=1
        )

        result = next(iter(reader), None)

        if result is None:
            return None

        raw_data, parsed_data = result
        return parsed_data

    except Exception:
        return None


def parsed_to_fields(parsed):
    fields = []

    if parsed is None:
        return fields

    try:
        parsed_values = vars(parsed)
    except Exception:
        return fields

    for key, value in parsed_values.items():
        if str(key).startswith("_"):
            continue

        if key in {
            "identity",
            "ismsm",
            "payload",
            "serialize",
        }:
            continue

        if value is None:
            continue

        metadata = get_field_metadata(key)

        fields.append({
            "field": str(key),
            "name": resolve_field_name(key),
            "value": make_json_safe(value),
            "type": make_json_safe(metadata["type"]),
            "bits": make_json_safe(metadata["bits"]),
            "scale": make_json_safe(metadata["scale"]),
            "unit": metadata["unit"],
        })

    return fields


def read_rtcm_frames(file_path):
    if not file_path.exists():
        raise FileNotFoundError(
            f"Recording not found: {file_path}"
        )

    data = file_path.read_bytes()
    frames, _ = extract_frames(data)

    return frames


# =========================================================
# LIVE STREAM STATE
# =========================================================

live_lock = Lock()

live_client = None
live_thread = None

live_state = {
    "status": "DISCONNECTED",
    "source": "NXRTK-MSM5",
    "host": "",
    "port": 0,
    "mountpoint": "",
    "started_at": None,
    "last_data_at": None,
    "bytes_received": 0,
    "valid_frames": 0,
    "crc_errors": 0,
    "decode_errors": 0,
    "message_counts": {},
    "message_last_seen": {},
    "message_bytes": {},
    "last_message_type": None,
    "last_message_hex": "",
    "last_fields": [],
    "error": None,
}

recording_lock = Lock()

recording_state = {
    "active": False,
    "file": None,
    "started_at": None,
    "bytes": 0,
    "frames": 0,
}


def reset_live_state():
    with live_lock:
        live_state.update({
            "status": "CONNECTING",
            "started_at": datetime.utcnow().isoformat(),
            "last_data_at": None,
            "bytes_received": 0,
            "valid_frames": 0,
            "crc_errors": 0,
            "decode_errors": 0,
            "message_counts": {},
            "message_last_seen": {},
            "message_bytes": {},
            "last_message_type": None,
            "last_message_hex": "",
            "last_fields": [],
            "error": None,
        })


def update_live_frame(frame):
    message_type = get_message_type(frame)

    if message_type is None:
        return

    now = datetime.utcnow().isoformat()
    parsed = decode_frame(frame)

    with live_lock:
        live_state["valid_frames"] += 1
        live_state["bytes_received"] += len(frame)
        live_state["last_data_at"] = now
        live_state["last_message_type"] = message_type
        live_state["last_message_hex"] = frame.hex().upper()

        live_state["message_counts"][message_type] = (
            live_state["message_counts"].get(message_type, 0) + 1
        )

        live_state["message_last_seen"][message_type] = now

        live_state["message_bytes"][message_type] = (
            live_state["message_bytes"].get(message_type, 0)
            + len(frame)
        )

        fields = []
        decode_status = "INVALID"

        if parsed is not None:
            fields = parsed_to_fields(parsed)
            decode_status = "VALID"
        else:
            live_state["decode_errors"] += 1

        if "message_latest" not in live_state:
            live_state["message_latest"] = {}

        live_state["message_latest"][message_type] = {
            "raw_hex": frame.hex().upper(),
            "raw_size": len(frame),
            "crc": "VALID",
            "decoder": "pyrtcm",
            "decode": decode_status,
            "decoded_field_count": len(fields),
            "fields": fields,
            "last_seen": now,
        }

        if parsed is not None:
            live_state["last_fields"] = fields

def save_recording_data(data, frames):
    with recording_lock:
        if not recording_state["active"]:
            return

        path = Path(recording_state["file"])

        with path.open("ab") as output:
            output.write(data)

        recording_state["bytes"] += len(data)
        recording_state["frames"] += len(frames)


def live_worker():
    global live_client

    reset_live_state()

    client = NTRIPClient()
    live_client = client

    buffer = b""

    try:
        client.connect()

        with live_lock:
            live_state["status"] = "CONNECTED"
            live_state["host"] = client.host or ""
            live_state["port"] = client.port
            live_state["mountpoint"] = client.mountpoint or ""

        while client.connected:
            data = client.read(8192)

            if not data:
                time.sleep(0.05)
                continue

            buffer += data

            frames, buffer = extract_frames(buffer)

            for frame in frames:
                update_live_frame(frame)

            save_recording_data(data, frames)

    except Exception as exc:
        with live_lock:
            live_state["status"] = "ERROR"
            live_state["error"] = str(exc)

    finally:
        client.close()

        with live_lock:
            if live_state["status"] != "ERROR":
                live_state["status"] = "DISCONNECTED"

        live_client = None


def start_live_worker():
    global live_thread

    if live_thread and live_thread.is_alive():
        return False

    live_thread = Thread(
        target=live_worker,
        daemon=True,
        name="rtcm-live-worker"
    )

    live_thread.start()

    return True


def stop_live_worker():
    global live_client

    if live_client:
        live_client.close()

    with live_lock:
        live_state["status"] = "DISCONNECTED"


# =========================================================
# START LIVE STREAM AUTOMATICALLY
# =========================================================

@app.on_event("startup")
def startup():
    start_live_worker()


@app.on_event("shutdown")
def shutdown():
    stop_live_worker()


# =========================================================
# LIVE STATUS
# =========================================================

@app.get("/api/live/status")
def live_status():
    with live_lock:
        data = dict(live_state)
        data["message_counts"] = dict(live_state["message_counts"])
        data["message_last_seen"] = dict(
            live_state["message_last_seen"]
        )
        data["message_bytes"] = dict(
            live_state["message_bytes"]
        )

    with recording_lock:
        data["recording"] = dict(recording_state)

    return data


# =========================================================
# LIVE MESSAGE SUMMARY
# =========================================================

@app.get("/api/live/messages")
def live_messages():
    with live_lock:
        counts = dict(live_state["message_counts"])
        last_seen = dict(live_state["message_last_seen"])
        message_bytes = dict(live_state["message_bytes"])

        total = live_state["valid_frames"]

    messages = []

    for message_type in sorted(counts):
        messages.append({
            "message_type": message_type,
            "description": MESSAGE_DESCRIPTIONS.get(
                message_type,
                "Unknown RTCM message"
            ),
            "count": counts[message_type],
            "last_seen": last_seen.get(message_type),
            "bytes": message_bytes.get(message_type, 0),
            "crc": "VALID",
        })

    return {
        "source": "NXRTK-MSM5",
        "status": live_state["status"],
        "total_frames": total,
        "messages": messages,
    }


# =========================================================
# LIVE MESSAGE DETAIL
# =========================================================

@app.get("/api/live/message/{message_type}")
def live_message(message_type: int):
    with live_lock:
        count = live_state["message_counts"].get(message_type, 0)
        last_seen = live_state["message_last_seen"].get(message_type)

        latest = live_state.get("message_latest", {}).get(message_type, {})

        raw_hex = latest.get("raw_hex", "")
        raw_size = latest.get("raw_size", 0)
        fields = list(latest.get("fields", []))
        decode_status = latest.get("decode", "INVALID")

    if count == 0:
        raise HTTPException(
            status_code=404,
            detail=f"Live RTCM message {message_type} not received yet"
        )

    return {
        "message_type": message_type,
        "description": MESSAGE_DESCRIPTIONS.get(
            message_type,
            "Unknown RTCM message"
        ),
        "count": count,
        "last_seen": last_seen,
        "crc": "VALID",
        "decoder": "pyrtcm",
        "raw_hex": raw_hex,
        "raw_size": raw_size,
        "decode": decode_status,
        "decoded_field_count": len(fields),
        "fields": fields,
    }


# =========================================================
# LIVE STREAM CONTROL
# =========================================================

@app.post("/api/live/start")
def live_start():
    started = start_live_worker()

    return {
        "started": started,
        "status": live_state["status"]
    }


@app.post("/api/live/stop")
def live_stop():
    stop_live_worker()

    return {
        "stopped": True,
        "status": live_state["status"]
    }


# =========================================================
# RECORDING CONTROL
# =========================================================

@app.post("/api/recording/start")
def recording_start():
    with recording_lock:
        if recording_state["active"]:
            return {
                "active": True,
                "file": recording_state["file"]
            }

        filename = (
            "live_"
            + datetime.now().strftime("%Y%m%d_%H%M%S")
            + ".bin"
        )

        path = RECORDINGS_DIR / filename
        path.touch()

        recording_state.update({
            "active": True,
            "file": str(path),
            "started_at": datetime.utcnow().isoformat(),
            "bytes": 0,
            "frames": 0,
        })

    return {
        "active": True,
        "file": filename,
        "started_at": recording_state["started_at"],
    }


@app.post("/api/recording/stop")
def recording_stop():
    with recording_lock:
        filename = (
            Path(recording_state["file"]).name
            if recording_state["file"]
            else None
        )

        result = {
            "active": False,
            "file": filename,
            "bytes": recording_state["bytes"],
            "frames": recording_state["frames"],
            "started_at": recording_state["started_at"],
        }

        recording_state.update({
            "active": False,
            "file": None,
            "started_at": None,
            "bytes": 0,
            "frames": 0,
        })

    return result


@app.get("/api/recording/status")
def recording_status():
    with recording_lock:
        return dict(recording_state)


# =========================================================
# DOWNLOAD LATEST / SELECTED RECORDING
# =========================================================

@app.get("/api/rtcm/download")
def download_recording():
    files = sorted(
        RECORDINGS_DIR.glob("*.bin"),
        key=lambda item: item.stat().st_mtime,
        reverse=True
    )

    if not files:
        raise HTTPException(
            status_code=404,
            detail="No RTCM recording available"
        )

    path = files[0]

    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=path.name
    )


# =========================================================
# HISTORICAL RECORDING
# =========================================================

@app.get("/api/rtcm/messages")
def list_messages():
    if not RECORDING_FILE.exists():
        raise HTTPException(
            status_code=404,
            detail="Recording file not found"
        )

    frames = read_rtcm_frames(RECORDING_FILE)
    counts = {}

    for frame in frames:
        message_type = get_message_type(frame)

        if message_type is not None:
            counts[message_type] = (
                counts.get(message_type, 0) + 1
            )

    messages = []

    for message_type in sorted(counts):
        messages.append({
            "message_type": message_type,
            "description": MESSAGE_DESCRIPTIONS.get(
                message_type,
                "Unknown RTCM message"
            ),
            "count": counts[message_type],
        })

    return {
        "recording": RECORDING_FILE.name,
        "total_frames": len(frames),
        "messages": messages,
    }


@app.get("/api/rtcm/message/{message_type}")
def get_message(message_type: int):
    if not RECORDING_FILE.exists():
        raise HTTPException(
            status_code=404,
            detail="Recording file not found"
        )

    frames = read_rtcm_frames(RECORDING_FILE)
    matching_frame = None

    for frame in frames:
        if get_message_type(frame) == message_type:
            matching_frame = frame
            break

    if matching_frame is None:
        raise HTTPException(
            status_code=404,
            detail=f"RTCM message {message_type} not found"
        )

    crc_valid = check_crc(matching_frame)
    parsed = decode_frame(matching_frame)
    fields = parsed_to_fields(parsed)

    return {
        "message_type": message_type,
        "description": MESSAGE_DESCRIPTIONS.get(
            message_type,
            "Unknown RTCM message"
        ),
        "raw_size": len(matching_frame),
        "crc": "VALID" if crc_valid else "INVALID",
        "decoder": "pyrtcm",
        "raw_hex": matching_frame.hex().upper(),
        "decoded_field_count": len(fields),
        "fields": fields,
    }


# =========================================================
# RECORDING INFORMATION
# =========================================================

@app.get("/api/recording")
def recording_info():
    if not RECORDING_FILE.exists():
        raise HTTPException(
            status_code=404,
            detail="Recording file not found"
        )

    frames = read_rtcm_frames(RECORDING_FILE)

    counts = {}
    crc_errors = 0
    total_bytes = 0

    for frame in frames:
        message_type = get_message_type(frame)

        if message_type is not None:
            counts[message_type] = (
                counts.get(message_type, 0) + 1
            )

        total_bytes += len(frame)

        if not check_crc(frame):
            crc_errors += 1

    return {
        "file": RECORDING_FILE.name,
        "size_bytes": RECORDING_FILE.stat().st_size,
        "frame_count": len(frames),
        "message_count": len(counts),
        "crc_errors": crc_errors,
        "total_frame_bytes": total_bytes,
        "message_counts": counts,
    }


# =========================================================
# HEALTH
# =========================================================

@app.get("/api/health")
def health():
    return {
        "status": "OK",
        "decoder": "pyrtcm",
        "recording_available": RECORDING_FILE.exists(),
        "live_stream": live_state["status"],
    }


# =========================================================
# ROOT
# =========================================================

@app.get("/")
def root():
    return {
        "name": "RTCM Dashboard API",
        "status": "running",
        "decoder": "pyrtcm",
        "live_stream": live_state["status"],
    }
