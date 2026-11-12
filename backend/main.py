from fastapi import FastAPI, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware

from pathlib import Path
from datetime import datetime, timezone, timedelta
from threading import Thread, Lock, Event
import io
import json
import re
import time
import os
import math
from supabase import create_client, Client
from dotenv import load_dotenv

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
# SUPABASE STORAGE
# =========================================================

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")
SUPABASE_BUCKET = "rtcm-history"

supabase: Client | None = None

def upload_recording_to_supabase(path: Path):
    """Upload one recording file to private Supabase storage."""
    if supabase is None or not path.exists():
        return False

    try:
        object_name = path.name
        with path.open("rb") as file:
            supabase.storage.from_(SUPABASE_BUCKET).upload(
                path=object_name,
                file=file,
                file_options={
                    "upsert": "true",
                    "content-type": "application/octet-stream",
                    "cache-control": "3600",
                },
            )
        return True
    except Exception as exc:
        print(f"Supabase upload failed for {path.name}: {exc}")
        return False


if SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY:
    supabase = create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)


def upload_storage_object(object_name: str, content: bytes, content_type: str):
    """Upload or replace one object in private Supabase Storage."""
    if supabase is None:
        return False
    try:
        supabase.storage.from_(SUPABASE_BUCKET).upload(
            path=object_name,
            file=content,
            file_options={
                "upsert": "true",
                "content-type": content_type,
                "cache-control": "3600",
            },
        )
        return True
    except Exception as exc:
        print(f"Supabase upload failed for {object_name}: {exc}")
        return False


def upload_recording_bundle(path: Path):
    """Upload a recording and its History metadata sidecars."""
    if supabase is None or not path.exists():
        return False

    files = [
        (path, "application/octet-stream"),
        (path.with_suffix(".json"), "application/json"),
        (path.with_suffix(".timeline.jsonl"), "application/x-ndjson"),
    ]

    success = True
    with supabase_upload_lock:
        for file_path, content_type in files:
            if file_path.exists():
                try:
                    uploaded = upload_storage_object(
                        file_path.name,
                        file_path.read_bytes(),
                        content_type,
                    )
                    success = uploaded and success
                except OSError as exc:
                    print(f"Could not read {file_path.name}: {exc}")
                    success = False

    return success


def download_recording_from_supabase(filename: str):
    """Download a private Storage object; return None if unavailable."""
    if supabase is None:
        return None
    try:
        return supabase.storage.from_(SUPABASE_BUCKET).download(filename)
    except Exception as exc:
        print(f"Supabase download failed for {filename}: {exc}")
        return None



def list_supabase_recordings():
    """List RTCM binary recordings stored in Supabase."""
    if supabase is None:
        return []

    try:
        objects = supabase.storage.from_(SUPABASE_BUCKET).list(
            "",
            {
                "limit": 1000,
                "offset": 0,
                "sortBy": {"column": "name", "order": "desc"},
            },
        )
        return [
            item for item in objects
            if item.get("name", "").endswith(".bin")
        ]
    except Exception as exc:
        print(f"Supabase recording list failed: {exc}")
        return []


def ensure_recording_local(filename: str):
    """Return a local recording, downloading it from Supabase if needed."""
    if Path(filename).name != filename:
        return None

    path = RECORDINGS_DIR / filename

    if path.exists() and path.is_file():
        return path

    content = download_recording_from_supabase(filename)
    if content is None:
        return None

    try:
        path.write_bytes(content)
        return path
    except OSError as exc:
        print(f"Could not cache recording {filename}: {exc}")
        return None


def ensure_sidecar_local(filename: str):
    """Download a JSON or timeline sidecar when it is not cached locally."""
    if Path(filename).name != filename:
        return None

    path = RECORDINGS_DIR / filename

    if path.exists() and path.is_file():
        return path

    content = download_recording_from_supabase(filename)
    if content is None:
        return None

    try:
        path.write_bytes(content)
        return path
    except OSError as exc:
        print(f"Could not cache sidecar {filename}: {exc}")
        return None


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
# CLEAN FIELD NAME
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

    name = re.sub(
        r"(?<=[a-z])(?=[A-Z])",
        " ",
        name
    )

    name = re.sub(
        r"(?<=[A-Z])(?=[A-Z][a-z])",
        " ",
        name
    )

    name = re.sub(
        r"\s+",
        " ",
        name
    ).strip()

    return name


# =========================================================
# PYRTCM DESCRIPTION
# =========================================================

def get_pyrtcm_description(field_name):

    try:
        definition = RTCM_DATA_FIELDS.get(field_name)

        if isinstance(definition, (list, tuple)):
            # pyrtcm definitions store the field description
            # after the data type, bit length and scale.
            for item in reversed(definition):
                if isinstance(item, str):
                    item = item.strip()
                    if item and not item.isdigit():
                        if item.upper() not in {
                            "UINT", "INT", "BIT", "BOOL",
                            "CHAR", "STRING", "FLOAT"
                        }:
                            return clean_name(item)

        elif isinstance(definition, str):
            definition = definition.strip()
            if definition and not definition.isdigit():
                return clean_name(definition)

    except Exception:
        pass

    try:
        result = datadesc(field_name)
        if result:
            result = str(result).strip()
            if result and not result.isdigit():
                if result.upper() not in {
                    "UINT", "INT", "BIT", "BOOL",
                    "CHAR", "STRING", "FLOAT"
                }:
                    return clean_name(result)

    except Exception:
        pass

    return None


# =========================================================
# FIELD NAME RESOLUTION
# =========================================================

def resolve_field_name(field_name):

    field_name = str(field_name)

    if field_name in VERIFIED_NAMES:
        return VERIFIED_NAMES[field_name]

    base_name = re.sub(
        r"_\d+$",
        "",
        field_name
    )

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


# =========================================================
# CRC-24Q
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

    received_crc = int.from_bytes(
        frame[-3:],
        byteorder="big"
    )

    calculated_crc = crc24q(
        frame[:-3]
    )

    return received_crc == calculated_crc


# =========================================================
# READ RTCM FRAMES
# =========================================================

def read_rtcm_frames(file_path):

    if not file_path.exists():

        raise FileNotFoundError(
            f"Recording not found: {file_path}"
        )

    data = file_path.read_bytes()

    frames = []

    i = 0

    while i < len(data):

        if data[i] != 0xD3:

            i += 1
            continue

        if i + 3 > len(data):
            break

        payload_length = (
            ((data[i + 1] & 0x03) << 8)
            | data[i + 2]
        )

        frame_length = (
            3
            + payload_length
            + 3
        )

        if i + frame_length > len(data):
            break

        frame = data[
            i:i + frame_length
        ]

        frames.append(frame)

        i += frame_length

    return frames


# =========================================================
# GET MESSAGE TYPE
# =========================================================

def get_message_type(frame):

    if len(frame) < 6:
        return None

    payload = frame[3:-3]

    if len(payload) < 2:
        return None

    return (
        (payload[0] << 4)
        | (payload[1] >> 4)
    )


# =========================================================
# PYRTCM DECODE
# =========================================================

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

    except Exception as e:

        print(
            "PYRTCM DECODE ERROR:",
            repr(e)
        )

        return None


# =========================================================
# CONVERT VALUE FOR JSON
# =========================================================

def make_json_safe(value):

    if value is None:
        return None

    if isinstance(value, bytes):
        return value.hex().upper()

    if isinstance(value, (str, int, float, bool)):
        return value

    if isinstance(value, (list, tuple)):

        return [
            make_json_safe(item)
            for item in value
        ]

    if isinstance(value, dict):

        return {
            str(key): make_json_safe(item)
            for key, item in value.items()
        }

    return str(value)


# =========================================================
# EXTRACT PYRTCM FIELDS
# =========================================================

def parsed_to_fields(parsed, gps_week=None):

    fields = []

    if parsed is None:
        return fields

    # -----------------------------------------------------
    # IMPORTANT:
    # pyrtcm stores decoded RTCM fields directly inside
    # vars(parsed), for example:
    #
    # DF002
    # DF003
    # DF004
    # DF397_01
    # DF400_01
    # DF403_01
    # PRN_01
    # CELLPRN_01
    # CELLSIG_01
    #
    # This is the exact structure confirmed by our
    # diagnostic test.
    # -----------------------------------------------------

    try:

        parsed_values = vars(parsed)

    except Exception as e:

        print(
            "FIELD EXTRACTION ERROR:",
            repr(e)
        )

        return fields

    for key, value in parsed_values.items():

        # Skip private/internal pyrtcm data
        if str(key).startswith("_"):
            continue

        # Skip helper properties
        if key in {
            "identity",
            "ismsm",
            "payload",
            "serialize",
        }:
            continue

        if value is None:
            continue

        safe_value = make_json_safe(value)

        fields.append({
            "field": str(key),
            "name": resolve_field_name(key),
            "value": safe_value
        })

    unix_epoch = get_unix_epoch_from_fields(
        fields,
        gps_week=gps_week
    )

    if unix_epoch is not None:
        fields.append({
            "field": "UNIX_EPOCH",
            "name": "Unix Epoch Time",
            "value": unix_epoch,
            "type": "INT",
            "bits": None,
            "scale": None,
            "unit": "s"
        })



    return fields




# =========================================================
# GPS WEEK / UNIX EPOCH
# =========================================================

def expand_gps_week(rtcm_week):
    """
    Expand the 10-bit RTCM GPS week number to the
    full GPS week number using the current GPS week.
    """

    gps_epoch = datetime(
        1980,
        1,
        6,
        tzinfo=timezone.utc
    )

    now = datetime.now(timezone.utc)

    current_week = int(
        (now - gps_epoch).total_seconds()
        // (7 * 86400)
    )

    candidates = [
        int(rtcm_week) + (1024 * offset)
        for offset in range(-3, 4)
    ]

    return min(
        candidates,
        key=lambda week: abs(week - current_week)
    )


def get_unix_epoch_from_fields(fields, gps_week=None):
    """
    Convert supported RTCM GNSS time-of-week fields
    to Unix Epoch seconds.

    Supported:
      DF004 - GPS GNSS Epoch Time
      DF248 - Galileo Epoch Time (TOW)
      DF427 - BeiDou Epoch Time (TOW)

    A GPS week is required because these fields contain
    time-of-week, not an absolute Unix timestamp.
    """

    epoch_ms = None
    system = None

    for field in fields:
        field_name = str(
            field.get("name", "")
        ).lower()

        field_key = str(
            field.get("field", "")
        )

        if (
            field_key == "DF004"
            or "gnss epoch time" in field_name
        ):
            epoch_ms = field.get("value")
            system = "GPS"
            break

        if (
            field_key == "DF248"
            or "galileo epoch time" in field_name
        ):
            epoch_ms = field.get("value")
            system = "GALILEO"
            break

        if (
            field_key == "DF427"
            or "bei dou epoch time" in field_name
        ):
            epoch_ms = field.get("value")
            system = "BEIDOU"
            break

    if epoch_ms is None or gps_week is None:
        return None

    try:
        tow_seconds = float(epoch_ms) / 1000.0

        gps_epoch = datetime(
            1980,
            1,
            6,
            tzinfo=timezone.utc
        )

        gps_seconds = (
            int(gps_week) * 7 * 86400
            + tow_seconds
        )

        gps_datetime = (
            gps_epoch
            + timedelta(seconds=gps_seconds)
        )

        # GPS time is ahead of UTC by 18 seconds.
        utc_datetime = (
            gps_datetime
            - timedelta(seconds=18)
        )

        # BeiDou time is ahead of UTC by 14 seconds.
        if system == "BEIDOU":
            utc_datetime += timedelta(seconds=14)

        return int(
            utc_datetime.timestamp()
        )

    except (
        TypeError,
        ValueError,
        OverflowError
    ):
        return None



# =========================================================
# LIVE STREAM STATE
# =========================================================

live_lock = Lock()

live_client = None
live_thread = None
live_stop_event = Event()

# PSIR: broadcast ephemeris storage
ephemeris_lock = Lock()
psir_station = {"station_id": None, "x": None, "y": None, "z": None, "height": None, "received_at": None}

def psir_ecef_to_geodetic(x, y, z):
    """Convert WGS84 ECEF coordinates to latitude, longitude and height."""
    a = 6378137.0
    f = 1.0 / 298.257223563
    e2 = f * (2.0 - f)

    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    lat = math.atan2(z, p * (1.0 - e2))

    for _ in range(12):
        sin_lat = math.sin(lat)
        n = a / math.sqrt(1.0 - e2 * sin_lat * sin_lat)
        height = p / max(math.cos(lat), 1e-12) - n
        updated = math.atan2(z, p * (1.0 - e2 * n / (n + height)))
        if abs(updated - lat) < 1e-12:
            lat = updated
            break
        lat = updated

    sin_lat = math.sin(lat)
    n = a / math.sqrt(1.0 - e2 * sin_lat * sin_lat)
    height = p / max(math.cos(lat), 1e-12) - n

    return {
        "latitude": math.degrees(lat),
        "longitude": math.degrees(lon),
        "height": height,
    }


def psir_gps_satellite_position(fields, utc_now=None):
    """Calculate GPS satellite ECEF position from RTCM 1019 broadcast ephemeris."""
    from datetime import datetime, timezone

    f = fields
    required = [
        "DF076", "DF079", "DF081", "DF086", "DF087", "DF088",
        "DF089", "DF090", "DF091", "DF092", "DF093", "DF094",
        "DF095", "DF096", "DF097", "DF098", "DF099", "DF100",
    ]
    if any(f.get(k) is None for k in required):
        raise ValueError("Incomplete GPS ephemeris")

    now = utc_now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    gps_epoch = datetime(1980, 1, 6, tzinfo=timezone.utc)
    elapsed = (now - gps_epoch).total_seconds() + 18.0  # GPS-UTC offset (18 seconds)
    current_week = int(elapsed // 604800)
    tow = elapsed - current_week * 604800

    eph_week = int(float(f["DF076"]))
    # Resolve the 10-bit GPS week rollover against the current week.
    while eph_week - current_week > 512:
        eph_week -= 1024
    while current_week - eph_week > 512:
        eph_week += 1024

    toe = float(f["DF093"])
    tk = tow - toe
    if tk > 302400:
        tk -= 604800
    elif tk < -302400:
        tk += 604800

    mu = 3.986005e14
    omega_e = 7.2921151467e-5
    sqrt_a = float(f["DF092"])
    a = sqrt_a * sqrt_a
    e = float(f["DF090"])
    n0 = math.sqrt(mu / (a ** 3))
    n = n0 + float(f["DF087"])
    M = float(f["DF088"]) + n * tk

    E = M
    for _ in range(20):
        next_E = E - (E - e * math.sin(E) - M) / (1.0 - e * math.cos(E))
        if abs(next_E - E) < 1e-13:
            E = next_E
            break
        E = next_E

    v = math.atan2(math.sqrt(1.0 - e * e) * math.sin(E), math.cos(E) - e)
    phi = v + float(f["DF099"])
    two_phi = 2.0 * phi

    du = float(f["DF089"]) * math.cos(two_phi) + float(f["DF091"]) * math.sin(two_phi)
    dr = float(f["DF086"]) * math.cos(two_phi) + float(f["DF098"]) * math.sin(two_phi)
    di = float(f["DF094"]) * math.cos(two_phi) + float(f["DF096"]) * math.sin(two_phi)

    u = phi + du
    r = a * (1.0 - e * math.cos(E)) + dr
    inc = float(f["DF097"]) + float(f["DF079"]) * tk + di

    x_orbit = r * math.cos(u)
    y_orbit = r * math.sin(u)
    omega = (
        float(f["DF095"])
        + (float(f["DF100"]) - omega_e) * tk
        - omega_e * toe
    )

    return {
        "x": x_orbit * math.cos(omega) - y_orbit * math.cos(inc) * math.sin(omega),
        "y": x_orbit * math.sin(omega) + y_orbit * math.cos(inc) * math.cos(omega),
        "z": y_orbit * math.sin(inc),
        "tk_seconds": tk,
        "gps_week": eph_week,
    }


def psir_galileo_satellite_position(fields, utc_now=None):
    """Calculate Galileo satellite ECEF position from RTCM 1046 ephemeris."""
    from datetime import datetime, timezone

    f = fields
    required = [
        "DF289", "DF292", "DF293", "DF297", "DF298", "DF299",
        "DF300", "DF301", "DF302", "DF303", "DF304", "DF305",
        "DF306", "DF307", "DF308", "DF309", "DF310", "DF311",
    ]
    if any(f.get(k) is None for k in required):
        raise ValueError("Incomplete Galileo ephemeris")

    now = utc_now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    # GST epoch: 1999-08-22 00:00:00 GST.
    # GST is aligned to UTC with a 13-second offset at the GST epoch.
    gst_epoch_utc = datetime(1999, 8, 22, 0, 0, tzinfo=timezone.utc)
    gst_elapsed = (now - gst_epoch_utc).total_seconds() + 13.0
    current_week = int(gst_elapsed // 604800)
    tow = gst_elapsed - current_week * 604800

    eph_week = int(float(f["DF289"]))
    while eph_week - current_week > 2048:
        eph_week -= 4096
    while current_week - eph_week > 2048:
        eph_week += 4096

    toe = float(f["DF304"])
    tk = tow - toe
    if tk > 302400:
        tk -= 604800
    elif tk < -302400:
        tk += 604800

    mu = 3.986004418e14
    omega_e = 7.2921151467e-5
    a = float(f["DF303"]) ** 2
    e = float(f["DF301"])
    n = math.sqrt(mu / (a ** 3)) + float(f["DF298"])
    M = float(f["DF299"]) + n * tk

    E = M
    for _ in range(20):
        next_E = E - (E - e * math.sin(E) - M) / (1.0 - e * math.cos(E))
        if abs(next_E - E) < 1e-13:
            E = next_E
            break
        E = next_E

    v = math.atan2(math.sqrt(1.0 - e * e) * math.sin(E), math.cos(E) - e)
    phi = v + float(f["DF310"])
    two_phi = 2.0 * phi

    u = phi + float(f["DF300"]) * math.cos(two_phi) + float(f["DF302"]) * math.sin(two_phi)
    r = a * (1.0 - e * math.cos(E)) + float(f["DF297"]) * math.cos(two_phi) + float(f["DF309"]) * math.sin(two_phi)
    inc = float(f["DF308"]) + float(f["DF292"]) * tk + float(f["DF305"]) * math.cos(two_phi) + float(f["DF307"]) * math.sin(two_phi)

    x_orbit = r * math.cos(u)
    y_orbit = r * math.sin(u)
    omega = float(f["DF306"]) + (float(f["DF311"]) - omega_e) * tk - omega_e * toe

    return {
        "x": x_orbit * math.cos(omega) - y_orbit * math.cos(inc) * math.sin(omega),
        "y": x_orbit * math.sin(omega) + y_orbit * math.cos(inc) * math.cos(omega),
        "z": y_orbit * math.sin(inc),
        "tk_seconds": tk,
        "gst_week": eph_week,
    }


def psir_beidou_satellite_position(fields, satellite_id=None, utc_now=None):
    """Calculate BeiDou satellite ECEF position from RTCM 1042 ephemeris."""
    from datetime import datetime, timezone

    f = fields
    required = [
        "DF489", "DF491", "DF493", "DF494", "DF495", "DF496",
        "DF498", "DF499", "DF500", "DF501", "DF502", "DF503",
        "DF504", "DF505", "DF506", "DF507", "DF508", "DF509",
        "DF510", "DF511", "DF512",
    ]
    if any(f.get(k) is None for k in required):
        raise ValueError("Incomplete BeiDou ephemeris")

    now = utc_now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    # BDT epoch is 2006-01-01. BDT is currently UTC + 4 seconds.
    bdt_epoch = datetime(2006, 1, 1, tzinfo=timezone.utc)
    bdt_elapsed = (now - bdt_epoch).total_seconds() + 4.0
    current_week = int(bdt_elapsed // 604800)
    tow = bdt_elapsed - current_week * 604800

    eph_week = int(float(f["DF489"]))
    while eph_week - current_week > 512:
        eph_week -= 1024
    while current_week - eph_week > 512:
        eph_week += 1024

    toe = float(f["DF505"])
    tk = tow - toe
    if tk > 302400:
        tk -= 604800
    elif tk < -302400:
        tk += 604800

    mu = 3.986004418e14
    omega_e = 7.2921150e-5
    a = float(f["DF504"]) ** 2
    e = float(f["DF502"])
    n = math.sqrt(mu / (a ** 3)) + float(f["DF499"])
    M = float(f["DF500"]) + n * tk

    E = M
    for _ in range(20):
        next_E = E - (E - e * math.sin(E) - M) / (1.0 - e * math.cos(E))
        if abs(next_E - E) < 1e-13:
            E = next_E
            break
        E = next_E

    v = math.atan2(math.sqrt(1.0 - e * e) * math.sin(E), math.cos(E) - e)
    phi = v + float(f["DF511"])
    two_phi = 2.0 * phi

    u = phi + float(f["DF501"]) * math.cos(two_phi) + float(f["DF503"]) * math.sin(two_phi)
    r = a * (1.0 - e * math.cos(E)) + float(f["DF498"]) * math.cos(two_phi) + float(f["DF510"]) * math.sin(two_phi)
    inc = float(f["DF509"]) + float(f["DF491"]) * tk + float(f["DF506"]) * math.cos(two_phi) + float(f["DF508"]) * math.sin(two_phi)

    x_orbit = r * math.cos(u)
    y_orbit = r * math.sin(u)
    omega = float(f["DF507"]) + (float(f["DF512"]) - omega_e) * tk - omega_e * toe

    # BeiDou GEO satellites require the additional Earth-rotation tilt transform.
    # GEO PRNs 1-5 are treated separately; other PRNs use the standard MEO/IGSO model.
    is_geo = satellite_id is not None and int(satellite_id) in {1, 2, 3, 4, 5}
    if is_geo:
        xg = x_orbit * math.cos(omega) - y_orbit * math.cos(inc) * math.sin(omega)
        yg = x_orbit * math.sin(omega) + y_orbit * math.cos(inc) * math.cos(omega)
        zg = y_orbit * math.sin(inc)
        angle = omega_e * tk
        tilt = math.radians(-5.0)
        return {
            "x": xg * math.cos(angle) + yg * math.sin(angle) * math.cos(tilt) + zg * math.sin(angle) * math.sin(tilt),
            "y": -xg * math.sin(angle) + yg * math.cos(angle) * math.cos(tilt) + zg * math.cos(angle) * math.sin(tilt),
            "z": -yg * math.sin(tilt) + zg * math.cos(tilt),
            "tk_seconds": tk,
            "bdt_week": eph_week,
            "orbit_type": "GEO",
        }

    return {
        "x": x_orbit * math.cos(omega) - y_orbit * math.cos(inc) * math.sin(omega),
        "y": x_orbit * math.sin(omega) + y_orbit * math.cos(inc) * math.cos(omega),
        "z": y_orbit * math.sin(inc),
        "tk_seconds": tk,
        "bdt_week": eph_week,
        "orbit_type": "MEO/IGSO",
    }


def psir_glonass_satellite_position(fields, utc_now=None):
    """Propagate GLONASS ECEF state using broadcast position, velocity and acceleration."""
    from datetime import datetime, timezone

    f = fields
    required = ["DF107", "DF110", "DF111", "DF112", "DF113",
                "DF114", "DF115", "DF116", "DF117", "DF118", "DF119"]
    if any(f.get(k) is None for k in required):
        raise ValueError("Incomplete GLONASS ephemeris")

    now = utc_now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    # GLONASS broadcast epoch is expressed as Moscow time.
    utc_seconds = (
        now.hour * 3600 + now.minute * 60 + now.second
        + now.microsecond / 1e6
    )
    moscow_seconds = (utc_seconds + 3 * 3600) % 86400
    tk = moscow_seconds - float(f["DF107"])
    if tk > 43200:
        tk -= 86400
    elif tk < -43200:
        tk += 86400

    # Broadcast state vectors are in km, km/s and km/s².
    x0, y0, z0 = (float(f[k]) * 1000 for k in ("DF112", "DF115", "DF118"))
    vx0, vy0, vz0 = (float(f[k]) * 1000 for k in ("DF111", "DF114", "DF117"))
    ax_b, ay_b, az_b = (float(f[k]) * 1000 for k in ("DF113", "DF116", "DF119"))

    mu = 3.9860044e14
    ae = 6378136.0
    omega = 7.292115e-5
    j2 = 1.0826257e-3

    # Integrate the GLONASS equations of motion using RK4.
    def derivative(state):
        x, y, z, vx, vy, vz = state
        r2 = x*x + y*y + z*z
        r = math.sqrt(r2)
        r3 = r2 * r
        z_ratio = (z*z) / r2
        common = -mu / r3
        j2_factor = 1.5 * j2 * mu * ae*ae / (r2*r3)
        ax = common*x + j2_factor*x*(1 - 5*z_ratio) + omega*omega*x + 2*omega*vy + ax_b
        ay = common*y + j2_factor*y*(1 - 5*z_ratio) + omega*omega*y - 2*omega*vx + ay_b
        az = common*z + j2_factor*z*(3 - 5*z_ratio) + az_b
        return (vx, vy, vz, ax, ay, az)

    state = (x0, y0, z0, vx0, vy0, vz0)
    remaining = tk
    while abs(remaining) > 1e-9:
        h = math.copysign(min(30.0, abs(remaining)), remaining)
        k1 = derivative(state)
        s2 = tuple(a + h*b/2 for a, b in zip(state, k1))
        k2 = derivative(s2)
        s3 = tuple(a + h*b/2 for a, b in zip(state, k2))
        k3 = derivative(s3)
        s4 = tuple(a + h*b for a, b in zip(state, k3))
        k4 = derivative(s4)
        state = tuple(
            a + h*(b + 2*c + 2*d + e)/6
            for a, b, c, d, e in zip(state, k1, k2, k3, k4)
        )
        remaining -= h

    return {
        "x": state[0], "y": state[1], "z": state[2],
        "tk_seconds": tk,
        "orbit_type": "GLONASS ECEF numerical",
    }


def psir_satellite_elevation(satellite, station):
    """Calculate satellite elevation above a reference station in degrees."""
    x, y, z = station["x"], station["y"], station["z"]
    geo = psir_ecef_to_geodetic(x, y, z)
    lat = math.radians(geo["latitude"])
    lon = math.radians(geo["longitude"])

    dx = satellite["x"] - x
    dy = satellite["y"] - y
    dz = satellite["z"] - z

    east = -math.sin(lon) * dx + math.cos(lon) * dy
    north = (
        -math.sin(lat) * math.cos(lon) * dx
        - math.sin(lat) * math.sin(lon) * dy
        + math.cos(lat) * dz
    )
    up = (
        math.cos(lat) * math.cos(lon) * dx
        + math.cos(lat) * math.sin(lon) * dy
        + math.sin(lat) * dz
    )
    return math.degrees(math.atan2(up, math.hypot(east, north)))


ephemeris_store = {
    "1019": {},
    "1020": {},
    "1042": {},
    "1046": {},
}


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
    "message_latest": {},
    "satellite_tracking": {},
    "last_message_type": None,
    "last_message_hex": "",
    "last_fields": [],
    "error": None,
}

recording_lock = Lock()
supabase_upload_lock = Lock()

recording_state = {
    "active": False,
    "file": None,
    "started_at": None,
    "bytes": 0,
    "frames": 0,
}

auto_recording_state = {
    "active": False,
    "file": None,
    "started_at": None,
    "bytes": 0,
    "frames": 0,
    "segment": None,
    "history_cache": None,
    "last_upload_at": None,
    "upload_in_progress": False,
}

AUTO_RECORDING_RETENTION_DAYS = 1


def cleanup_old_recordings():
    cutoff = datetime.now(timezone.utc) - timedelta(
        days=AUTO_RECORDING_RETENTION_DAYS
    )

    active_file = auto_recording_state.get("file")
    active_name = Path(active_file).name if active_file else None

    # Clean up only automatic local recordings.
    for path in RECORDINGS_DIR.glob("auto_*.bin"):
        if path.name == active_name:
            continue

        try:
            segment_time = datetime.strptime(
                path.name[5:-4], "%Y%m%d_%H%M"
            ).replace(tzinfo=timezone.utc)

            if segment_time < cutoff:
                path.unlink()

                for old_file in (
                    path.with_suffix(".json"),
                    path.with_suffix(".timeline.jsonl"),
                ):
                    try:
                        old_file.unlink()
                    except OSError:
                        pass

        except (OSError, ValueError):
            continue

    # Apply the same filename-based retention to Supabase.
    if supabase is not None:
        try:
            expired_objects = []

            for item in list_supabase_recordings():
                filename = item.get("name", "")

                if not filename.startswith("auto_") or not filename.endswith(".bin"):
                    continue

                try:
                    segment_time = datetime.strptime(
                        filename[5:-4], "%Y%m%d_%H%M"
                    ).replace(tzinfo=timezone.utc)
                except ValueError:
                    continue

                if segment_time < cutoff:
                    expired_objects.extend([
                        filename,
                        Path(filename).with_suffix(".json").name,
                        Path(filename).with_suffix(".timeline.jsonl").name,
                    ])

            if expired_objects:
                supabase.storage.from_(SUPABASE_BUCKET).remove(
                    list(dict.fromkeys(expired_objects))
                )
                print(
                    f"Supabase retention: removed "
                    f"{len(set(expired_objects))} expired objects."
                )

        except Exception as exc:
            print(f"Supabase retention cleanup failed: {exc}")

def history_cache_path(recording_path):
    return recording_path.with_suffix(".json")


def empty_history_cache(path):
    return {
        "version": 1,
        "file": path.name,
        "size_bytes": 0,
        "rtcm_messages": 0,
        "message_counts": {},
        "crc_errors": 0,
        "decode_errors": 0,
        "updated_at": None,
    }


def load_history_cache(path):
    cache_path = history_cache_path(path)

    try:
        data = json.loads(cache_path.read_text())
        if data.get("version") != 1 or data.get("file") != path.name:
            raise ValueError("invalid cache")
        return data
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return empty_history_cache(path)


def write_history_cache(path, cache):
    cache_path = history_cache_path(path)
    temp_path = cache_path.with_name(
        f"{cache_path.name}.{id(cache)}.tmp"
    )

    try:
        temp_path.write_text(
            json.dumps(cache, separators=(",", ":"))
        )
        temp_path.replace(cache_path)
    finally:
        try:
            temp_path.unlink()
        except OSError:
            pass


def build_history_cache(path):
    cache = empty_history_cache(path)

    for frame in read_rtcm_frames(path):
        if not check_crc(frame):
            cache["crc_errors"] += 1
            continue

        cache["rtcm_messages"] += 1

        message_type = get_message_type(frame)
        if message_type is not None:
            key = str(message_type)
            cache["message_counts"][key] = (
                cache["message_counts"].get(key, 0) + 1
            )

        if decode_frame(frame) is None:
            cache["decode_errors"] += 1

    cache["size_bytes"] = path.stat().st_size
    cache["updated_at"] = datetime.now(timezone.utc).isoformat()
    write_history_cache(path, cache)
    return cache


def get_history_cache(path):
    actual_size = path.stat().st_size
    cache = load_history_cache(path)

    if cache.get("size_bytes") != actual_size:
        return build_history_cache(path)

    return cache


def upload_active_recording_snapshot(path: Path):
    """Upload a consistent snapshot without blocking the live recording worker."""
    try:
        with supabase_upload_lock:
            with recording_lock:
                files = [
                    (path, "application/octet-stream"),
                    (path.with_suffix(".json"), "application/json"),
                    (path.with_suffix(".timeline.jsonl"), "application/x-ndjson"),
                ]
                snapshots = [
                    (file_path.name, file_path.read_bytes(), content_type)
                    for file_path, content_type in files
                    if file_path.exists()
                ]

            success = bool(snapshots) and snapshots[0][0] == path.name
            for name, content, content_type in snapshots:
                uploaded = upload_storage_object(name, content, content_type)
                success = uploaded and success

            if not success:
                print(f"Supabase snapshot upload incomplete: {path.name}")
    except Exception as exc:
        print(f"Supabase snapshot upload failed for {path.name}: {exc}")
    finally:
        with recording_lock:
            if auto_recording_state.get("file") == str(path):
                auto_recording_state["upload_in_progress"] = False


def schedule_active_recording_upload():
    """Schedule an upload at most once per minute; call while holding recording_lock."""
    state = auto_recording_state
    if not state.get("active") or state.get("upload_in_progress"):
        return

    now = datetime.now(timezone.utc)
    previous = state.get("last_upload_at")

    if previous:
        try:
            previous_time = datetime.fromisoformat(previous)
            if (now - previous_time).total_seconds() < 60:
                return
        except (TypeError, ValueError):
            pass

    filename = state.get("file")
    if not filename:
        return

    state["last_upload_at"] = now.isoformat()
    state["upload_in_progress"] = True

    Thread(
        target=upload_active_recording_snapshot,
        args=(Path(filename),),
        daemon=True,
    ).start()


def ensure_daily_recording():
    """Create a separate automatic RTCM recording every five minutes."""
    now = datetime.now(timezone.utc)
    minute = (now.minute // 5) * 5
    segment_key = now.strftime("%Y%m%d_%H") + f"{minute:02d}"

    previous_path = None

    with recording_lock:
        current_file = auto_recording_state.get("file")

        if (
            auto_recording_state.get("active")
            and auto_recording_state.get("segment") == segment_key
            and current_file
        ):
            return Path(current_file)

        if current_file:
            candidate = Path(current_file)
            if candidate.exists() and candidate.stat().st_size > 0:
                previous_path = candidate

        path = RECORDINGS_DIR / f"auto_{segment_key}.bin"
        path.touch(exist_ok=True)

        auto_recording_state.update({
            "active": True,
            "file": str(path),
            "started_at": now.isoformat(),
            "bytes": path.stat().st_size,
            "frames": 0,
            "segment": segment_key,
            "history_cache": load_history_cache(path),
        })

    if previous_path is not None:
        Thread(
            target=upload_recording_bundle,
            args=(previous_path,),
            daemon=True,
        ).start()

    cleanup_old_recordings()
    return path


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
            "message_latest": {},
            "satellite_tracking": {},
            "last_message_type": None,
            "last_message_hex": "",
            "last_fields": [],
            "gps_week": None,
            "error": None,
        })


def extract_satellite_ids(parsed, message_type):
    if parsed is None:
        return []

    constellation = {
        107: "G",
        108: "R",
        109: "E",
        112: "C",
    }.get(message_type // 10)

    if constellation is None:
        return []

    satellites = set()

    for key, value in vars(parsed).items():
        if re.fullmatch(r"PRN_\d+", str(key)) and value is not None:
            try:
                satellite_number = int(str(value).strip())
                satellites.add(f"{constellation}{satellite_number:02d}")
            except (ValueError, TypeError):
                continue

    return sorted(satellites)


def update_live_frame(frame):
    message_type = get_message_type(frame)

    if message_type is None:
        return

    now = datetime.utcnow().isoformat()
    crc_valid = check_crc(frame)

    if not crc_valid:
        with live_lock:
            live_state["crc_errors"] += 1
        return

    parsed = decode_frame(frame)

    if parsed is not None and hasattr(parsed, "DF076"):
        try:
            live_state["gps_week"] = expand_gps_week(
                int(getattr(parsed, "DF076"))
            )
        except (TypeError, ValueError):
            pass

    gps_week = live_state.get("gps_week")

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
            fields = parsed_to_fields(parsed, gps_week=gps_week)
            # PSIR: capture reference station coordinates from RTCM 1006
            if message_type in (1005, 1006):
                try:
                    x = float(getattr(parsed, "DF025"))
                    y = float(getattr(parsed, "DF026"))
                    z = float(getattr(parsed, "DF027"))

                    psir_station.update({
                        "station_id": getattr(parsed, "DF003", None),
                        "x": x,
                        "y": y,
                        "z": z,
                        "height": getattr(parsed, "DF028", None),
                        "received_at": now,
                    })
                except (AttributeError, TypeError, ValueError):
                    pass
            # PSIR: retain broadcast ephemeris per satellite
            ephemeris_id_fields = {
                1019: "DF009",
                1020: "DF038",
                1042: "DF488",
                1046: "DF252",
            }

            satellite_field = ephemeris_id_fields.get(message_type)

            if satellite_field:
                satellite_number = getattr(parsed, satellite_field, None)

                if satellite_number is not None:
                    satellite_key = str(int(satellite_number))

                    with ephemeris_lock:
                        ephemeris_store[str(message_type)][satellite_key] = {
                            "fields": fields,
                            "received_at": now,
                        }

            decode_status = "VALID"

            satellite_ids = extract_satellite_ids(parsed, message_type)
            message_key = str(message_type)

            satellite_data = live_state["satellite_tracking"].setdefault(
                message_key, {}
            )

            for satellite_id in satellite_ids:
                if satellite_id not in satellite_data:
                    satellite_data[satellite_id] = {
                        "first_seen": now,
                        "observations": 0,
                    }

                satellite_data[satellite_id]["last_seen"] = now
                satellite_data[satellite_id]["observations"] += 1
        else:
            live_state["decode_errors"] += 1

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


def save_recording_data(data, frames, frame_times=None):
    path = ensure_daily_recording()

    if frame_times is None:
        frame_times = [
            datetime.now(timezone.utc).isoformat()
            for _ in frames
        ]

    with recording_lock:
        with path.open("ab") as output:
            output.write(data)

        auto_recording_state["bytes"] += len(data)
        auto_recording_state["frames"] += len(frames)

        cache = auto_recording_state.get("history_cache")
        if cache is None:
            cache = load_history_cache(path)

        timeline_rows = []

        for index, frame in enumerate(frames):
            if not check_crc(frame):
                cache["crc_errors"] += 1
                continue

            cache["rtcm_messages"] += 1
            message_type = get_message_type(frame)

            if message_type is not None:
                key = str(message_type)
                cache["message_counts"][key] = (
                    cache["message_counts"].get(key, 0) + 1
                )

            decoded = decode_frame(frame)
            if decoded is None:
                cache["decode_errors"] += 1

            if message_type is not None:
                timestamp = (
                    frame_times[index]
                    if index < len(frame_times)
                    else datetime.now(timezone.utc).isoformat()
                )
                timeline_rows.append({
                    "timestamp_utc": timestamp,
                    "message_type": message_type,
                    "size_bytes": len(frame),
                    "crc_valid": True,
                    "decode_valid": decoded is not None,
                })

        timeline_file = path.with_suffix(".timeline.jsonl")
        if timeline_rows:
            with timeline_file.open("a", encoding="utf-8") as output:
                for row in timeline_rows:
                    output.write(
                        json.dumps(row, separators=(",", ":")) + "\n"
                    )

        cache["size_bytes"] = path.stat().st_size
        cache["updated_at"] = datetime.now(timezone.utc).isoformat()
        auto_recording_state["history_cache"] = cache
        write_history_cache(path, cache)

        schedule_active_recording_upload()


def live_worker():
    global live_client

    reset_live_state()
    retry_delay = 5

    while not live_stop_event.is_set():
        client = NTRIPClient()
        live_client = client
        buffer = b""

        try:
            with live_lock:
                live_state["status"] = "CONNECTING"
                live_state["error"] = None

            client.connect()

            with live_lock:
                live_state["status"] = "CONNECTED"
                live_state["host"] = client.host or ""
                live_state["port"] = client.port
                live_state["mountpoint"] = client.mountpoint or ""

            while client.connected and not live_stop_event.is_set():
                data = client.read(8192)

                if not data:
                    if live_stop_event.wait(0.05):
                        break
                    continue

                chunk_received_at = datetime.now(timezone.utc).isoformat()
                buffer += data
                frames, buffer = extract_frames(buffer)

                frame_times = [chunk_received_at] * len(frames)

                for frame in frames:
                    update_live_frame(frame)

                save_recording_data(data, frames, frame_times)

            if not live_stop_event.is_set():
                raise ConnectionError("NTRIP connection disconnected")

        except Exception as exc:
            if not live_stop_event.is_set():
                with live_lock:
                    live_state["status"] = "ERROR"
                    live_state["error"] = str(exc)

        finally:
            try:
                client.close()
            except Exception:
                pass

            if live_client is client:
                live_client = None

        if not live_stop_event.is_set():
            with live_lock:
                live_state["status"] = "RECONNECTING"
            live_stop_event.wait(retry_delay)

    with live_lock:
        live_state["status"] = "DISCONNECTED"

def start_live_worker():
    global live_thread

    if live_thread and live_thread.is_alive():
        return False

    live_stop_event.clear()

    live_thread = Thread(
        target=live_worker,
        daemon=True,
        name="rtcm-live-worker"
    )

    live_thread.start()
    return True


def stop_live_worker():
    global live_client

    live_stop_event.set()

    client = live_client
    if client:
        try:
            client.close()
        except Exception:
            pass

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

@app.get("/api/psir/ephemeris")
def psir_ephemeris_status():
    with ephemeris_lock:
        result = {
            message_type: {
                "satellite_count": len(satellites),
                "satellites": {
                    satellite_id: {
                        "received_at": data["received_at"],
                        "fields": data["fields"],
                    }
                    for satellite_id, data in satellites.items()
                },
            }
            for message_type, satellites in ephemeris_store.items()
        }

    return {
        "feature": "PSIR",
        "status": "COLLECTING",
        "station": dict(psir_station),
        "ephemeris": result,
    }

@app.get("/api/psir/visibility")
def psir_visibility_status():
    from datetime import datetime, timezone, timedelta

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=60)
    freshness_cutoff = now - timedelta(hours=4)

    msm_map = {
        "1071": ("GPS", "1019", "G", psir_gps_satellite_position),
        "1072": ("GPS", "1019", "G", psir_gps_satellite_position),
        "1073": ("GPS", "1019", "G", psir_gps_satellite_position),
        "1074": ("GPS", "1019", "G", psir_gps_satellite_position),
        "1075": ("GPS", "1019", "G", psir_gps_satellite_position),
        "1076": ("GPS", "1019", "G", psir_gps_satellite_position),
        "1077": ("GPS", "1019", "G", psir_gps_satellite_position),
        "1081": ("GLONASS", "1020", "R", None),
        "1082": ("GLONASS", "1020", "R", None),
        "1083": ("GLONASS", "1020", "R", None),
        "1084": ("GLONASS", "1020", "R", None),
        "1085": ("GLONASS", "1020", "R", None),
        "1086": ("GLONASS", "1020", "R", None),
        "1087": ("GLONASS", "1020", "R", None),
        "1091": ("Galileo", "1046", "E", psir_galileo_satellite_position),
        "1092": ("Galileo", "1046", "E", psir_galileo_satellite_position),
        "1093": ("Galileo", "1046", "E", psir_galileo_satellite_position),
        "1094": ("Galileo", "1046", "E", psir_galileo_satellite_position),
        "1095": ("Galileo", "1046", "E", psir_galileo_satellite_position),
        "1096": ("Galileo", "1046", "E", psir_galileo_satellite_position),
        "1097": ("Galileo", "1046", "E", psir_galileo_satellite_position),
        "1121": ("BeiDou", "1042", "C", psir_beidou_satellite_position),
        "1122": ("BeiDou", "1042", "C", psir_beidou_satellite_position),
        "1123": ("BeiDou", "1042", "C", psir_beidou_satellite_position),
        "1124": ("BeiDou", "1042", "C", psir_beidou_satellite_position),
        "1125": ("BeiDou", "1042", "C", psir_beidou_satellite_position),
        "1126": ("BeiDou", "1042", "C", psir_beidou_satellite_position),
        "1127": ("BeiDou", "1042", "C", psir_beidou_satellite_position),
    }

    with ephemeris_lock:
        eph_snapshot = {
            msg: {sat: dict(data) for sat, data in sats.items()}
            for msg, sats in ephemeris_store.items()
        }
    with live_lock:
        tracking_snapshot = {
            msg: {sat: dict(data) for sat, data in sats.items()}
            for msg, sats in live_state["satellite_tracking"].items()
        }
    station = dict(psir_station)

    result = {}
    for message_type, (system, eph_type, prefix, calculator) in msm_map.items():
        observed = tracking_snapshot.get(message_type, {})
        received = sorted(
            sat for sat, data in observed.items()
            if data.get("last_seen")
            and datetime.fromisoformat(data["last_seen"]).replace(tzinfo=timezone.utc) >= cutoff
        )

        if calculator is None:
            result[message_type] = {
                "system": system,
                "status": "AWAITING_VALIDATION",
                "reason": "GLONASS propagation requires fresh ephemeris validation.",
                "visible": [],
                "received": received,
                "potentially_not_received": [],
                "visible_count": None,
                "received_count": len(received),
            }
            continue

        if not all(station.get(k) is not None for k in ("x", "y", "z")):
            result[message_type] = {
                "system": system, "status": "WAITING_FOR_STATION",
                "visible": [], "received": received,
                "potentially_not_received": [],
                "visible_count": 0, "received_count": len(received),
            }
            continue

        visible = []
        errors = []
        for sat, data in eph_snapshot.get(eph_type, {}).items():
            try:
                received_at = datetime.fromisoformat(data["received_at"]).replace(tzinfo=timezone.utc)
                if received_at < freshness_cutoff:
                    continue
                fields = {item["field"]: item["value"] for item in data["fields"]}
                position = (
                    calculator(fields, satellite_id=int(sat), utc_now=now)
                    if system == "BeiDou"
                    else calculator(fields, utc_now=now)
                )
                elevation = psir_satellite_elevation(position, station)
                if elevation >= 10.0:
                    visible.append({
                        "satellite": prefix + str(sat),
                        "elevation_degrees": round(elevation, 1),
                    })
            except Exception as exc:
                errors.append({"satellite": prefix + str(sat), "error": str(exc)})

        visible_ids = {item["satellite"] for item in visible}
        received_ids = set(received)
        result[message_type] = {
            "system": system,
            "status": "ACTIVE" if visible or received else "COLLECTING",
            "elevation_mask_degrees": 10,
            "visible": sorted(visible, key=lambda x: x["satellite"]),
            "received": received,
            "potentially_not_received": sorted(visible_ids - received_ids),
            "visible_count": len(visible),
            "received_count": len(received),
            "calculation_errors": errors,
        }

    return {
        "feature": "PSIR",
        "generated_at": now.isoformat(),
        "observation_window_seconds": 60,
        "ephemeris_max_age_hours": 4,
        "station": station,
        "message_types": result,
    }


@app.get("/api/live/status")
def live_status():
    with live_lock:
        data = dict(live_state)
        data["message_counts"] = dict(live_state["message_counts"])
        data["message_last_seen"] = dict(live_state["message_last_seen"])
        data["message_bytes"] = dict(live_state["message_bytes"])
        data["message_latest"] = dict(live_state["message_latest"])
        data["satellite_tracking"] = {
            message_type: {
                satellite_id: dict(details)
                for satellite_id, details in satellites.items()
            }
            for message_type, satellites
            in live_state["satellite_tracking"].items()
        }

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

        latest = live_state.get("message_latest", {}).get(
            message_type,
            {}
        )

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
    """Download the newest available local or Supabase RTCM recording."""
    sessions = history_sessions()

    if not sessions["sessions"]:
        raise HTTPException(
            status_code=404,
            detail="No RTCM recording available"
        )

    filename = sessions["sessions"][0]["file"]
    path = ensure_recording_local(filename)

    if path is None:
        raise HTTPException(
            status_code=404,
            detail="Latest RTCM recording could not be retrieved"
        )

    from fastapi.responses import FileResponse

    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=path.name
    )


# =========================================================
# LIST AVAILABLE MESSAGES
# =========================================================

@app.post("/api/history/import")
async def import_history_recording(file: UploadFile = File(...)):
    """Import dated RTCM recordings from a ZIP without unnecessarily re-decoding them."""
    import zipfile

    filename = Path(file.filename or "").name
    content = await file.read()
    await file.close()

    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")

    imported = []

    try:
        if filename.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                print("IMPORT DEBUG filename:", repr(filename), flush=True)
                print("IMPORT DEBUG ZIP entries:", [repr(i.filename) for i in archive.infolist()], flush=True)
                for info in archive.infolist():
                    if info.is_dir():
                        continue

                    member = Path(info.filename)
                    name = member.name

                    # Ignore folders and accept only dated recording/cache files.
                    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}\.(bin|json)", name):
                        continue

                    date_text = name[:10]
                    try:
                        datetime.strptime(date_text, "%Y-%m-%d")
                    except ValueError:
                        continue

                    destination = RECORDINGS_DIR / name

                    if name.endswith(".bin"):
                        if recording_state.get("file") == str(destination):
                            raise HTTPException(
                                status_code=409,
                                detail=f"Cannot import over the active recording: {name}"
                            )

                        data = archive.read(info)
                        if not data:
                            raise HTTPException(
                                status_code=400,
                                detail=f"Recording is empty: {name}"
                            )
                        destination.write_bytes(data)
                        imported.append(name)

                    else:
                        # Cache files are accepted only for the same dated recording.
                        cache_data = json.loads(archive.read(info).decode("utf-8"))
                        if cache_data.get("file") != f"{date_text}.bin":
                            continue
                        bin_path = RECORDINGS_DIR / f"{date_text}.bin"
                        if not bin_path.exists():
                            continue
                        if cache_data.get("size_bytes") != bin_path.stat().st_size:
                            continue
                        (RECORDINGS_DIR / name).write_text(
                            json.dumps(cache_data, separators=(",", ":")),
                            encoding="utf-8"
                        )

        else:
            raise HTTPException(
                status_code=400,
                detail="Upload a ZIP containing dated YYYY-MM-DD.bin and matching .json cache files"
            )

        if not imported:
            raise HTTPException(
                status_code=400,
                detail="No valid dated .bin recordings were found in the ZIP"
            )

        results = []
        for name in imported:
            path = RECORDINGS_DIR / name
            cache_path = path.with_suffix(".json")
            cache = None

            if cache_path.exists():
                try:
                    candidate = json.loads(cache_path.read_text(encoding="utf-8"))
                    if (
                        candidate.get("file") == name
                        and candidate.get("size_bytes") == path.stat().st_size
                    ):
                        cache = candidate
                except (ValueError, OSError):
                    cache = None

            # Only decode if a matching cache wasn't included or is invalid.
            if cache is None:
                cache = build_history_cache(path)

            results.append({
                "file": name,
                "size_bytes": path.stat().st_size,
                "rtcm_messages": cache.get("rtcm_messages", 0),
                "message_counts": cache.get("message_counts", {}),
                "crc_errors": cache.get("crc_errors", 0),
                "decode_errors": cache.get("decode_errors", 0),
            })

        return {"success": True, "imported": results}

    except HTTPException:
        raise
    except zipfile.BadZipFile:
        raise HTTPException(status_code=400, detail="Uploaded ZIP file is invalid")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not import recording: {exc}")


@app.get("/api/history/sessions")
def history_sessions():
    """Return the last 24 hours of local and Supabase RTCM recordings."""
    now = datetime.now(timezone.utc)
    last_24h = now - timedelta(days=1)
    retention_cutoff = now - timedelta(days=AUTO_RECORDING_RETENTION_DAYS)

    sessions = []
    seen = set()

    def add_session(filename, size_bytes, modified, cache):
        if filename in seen or size_bytes <= 0 or modified < retention_cutoff:
            return

        seen.add(filename)
        message_counts = dict(cache.get("message_counts", {}))

        try:
            recording_date = datetime.strptime(
                Path(filename).stem, "%Y-%m-%d"
            ).date()
        except ValueError:
            try:
                recording_date = datetime.strptime(
                    Path(filename).stem.replace("auto_", ""),
                    "%Y%m%d_%H%M",
                ).date()
            except ValueError:
                recording_date = modified.date()

        sessions.append({
            "file": filename,
            "size_bytes": size_bytes,
            "modified_unix": int(modified.timestamp()),
            "modified_utc": modified.isoformat(),
            "date": recording_date.isoformat(),
            "time": modified.strftime("%H:%M:%S"),
            "within_last_24h": modified >= last_24h,
            "rtcm_messages": int(cache.get("rtcm_messages", 0)),
            "message_types": len(message_counts),
            "message_counts": message_counts,
            "crc_errors": int(cache.get("crc_errors", 0)),
            "decode_errors": int(cache.get("decode_errors", 0)),
        })

    # Local recordings are preferred when the same file exists in both places.
    for path in RECORDINGS_DIR.glob("*.bin"):
        try:
            stat = path.stat()
            modified = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
            if stat.st_size <= 0 or modified < retention_cutoff:
                continue

            cache = get_history_cache(path)
            add_session(path.name, stat.st_size, modified, cache)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue

    # Add recordings that exist in Supabase but not on local disk.
    for item in list_supabase_recordings():
        filename = item.get("name", "")
        if not filename.endswith(".bin") or filename in seen:
            continue

        try:
            metadata = item.get("metadata") or {}
            size_bytes = int(metadata.get("size", 0))

            modified_text = item.get("updated_at") or item.get("created_at")
            if modified_text:
                modified = datetime.fromisoformat(
                    modified_text.replace("Z", "+00:00")
                ).astimezone(timezone.utc)
            else:
                modified = now

            if modified < retention_cutoff:
                continue

            # The JSON sidecar contains cached RTCM counts and error totals.
            sidecar = ensure_sidecar_local(
                Path(filename).with_suffix(".json").name
            )
            if sidecar is not None:
                cache = load_history_cache(RECORDINGS_DIR / filename)
            else:
                cache = {}

            size_bytes = max(
                size_bytes,
                int(cache.get("size_bytes", 0)),
            )

            add_session(filename, size_bytes, modified, cache)

        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue

    sessions.sort(
        key=lambda session: session["modified_unix"],
        reverse=True,
    )

    last_24h_sessions = [
        session for session in sessions
        if session["within_last_24h"]
    ]

    return {
        "count": len(sessions),
        "last_24h": {
            "session_count": len(last_24h_sessions),
            "data_bytes": sum(s["size_bytes"] for s in last_24h_sessions),
            "rtcm_messages": sum(s["rtcm_messages"] for s in last_24h_sessions),
            "message_types": len({
                mt
                for session in last_24h_sessions
                for mt in session["message_counts"]
            }),
            "crc_errors": sum(s["crc_errors"] for s in last_24h_sessions),
            "decode_errors": sum(s["decode_errors"] for s in last_24h_sessions),
        },
        "sessions": sessions,
    }


def get_history_recording_paths(filename: str):
    if Path(filename).name != filename:
        raise HTTPException(status_code=400, detail="Invalid recording filename")

    if filename.startswith("day_"):
        date_text = filename[4:]
        try:
            datetime.strptime(date_text, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid History date")

        sessions = history_sessions().get("sessions", [])
        paths = []
        seen = set()

        for session in sessions:
            name = session.get("file", "")
            if session.get("date") != date_text or not name or name in seen:
                continue
            seen.add(name)
            path = ensure_recording_local(name)
            if path is not None:
                paths.append(path)

        if not paths:
            raise HTTPException(status_code=404, detail="No recordings found for this date")
        return date_text, paths

    path = ensure_recording_local(filename)
    if path is None:
        raise HTTPException(status_code=404, detail="History recording not found in local cache or Supabase")
    return path.name, [path]


@app.get("/api/history/session/{filename}")
def history_session_messages(filename: str):
    recording_label, paths = get_history_recording_paths(filename)
    counts = {}
    total_frames = 0

    for path in paths:
        frames = read_rtcm_frames(path)
        total_frames += len(frames)
        for frame in frames:
            mt = get_message_type(frame)
            if mt is not None:
                counts[mt] = counts.get(mt, 0) + 1

    messages = [{
        "message_type": mt,
        "description": MESSAGE_DESCRIPTIONS.get(mt, "Unknown RTCM message"),
        "count": counts[mt]
    } for mt in sorted(counts)]

    return {
        "recording": recording_label,
        "segments": len(paths),
        "total_frames": total_frames,
        "messages": messages
    }


@app.get("/api/history/session/{filename}/message/{message_type}")
def history_session_message(filename: str, message_type: int):
    recording_label, paths = get_history_recording_paths(filename)
    matching_frame = None
    gps_week = None
    message_count = 0

    for path in paths:
        for frame in read_rtcm_frames(path):
            current_type = get_message_type(frame)

            if current_type == 1019 and gps_week is None:
                gps_parsed = decode_frame(frame)
                if gps_parsed is not None and hasattr(gps_parsed, "DF076"):
                    try:
                        gps_week = expand_gps_week(int(getattr(gps_parsed, "DF076")))
                    except (TypeError, ValueError):
                        pass

            if current_type == message_type:
                message_count += 1
                if matching_frame is None:
                    matching_frame = frame

    if matching_frame is None:
        raise HTTPException(status_code=404, detail=f"RTCM message {message_type} not found in history recording")

    parsed = decode_frame(matching_frame)
    fields = parsed_to_fields(parsed, gps_week=gps_week)

    return {
        "recording": recording_label,
        "message_type": message_type,
        "description": MESSAGE_DESCRIPTIONS.get(message_type, "Unknown RTCM message"),
        "count": message_count,
        "raw_size": len(matching_frame),
        "crc": "VALID" if check_crc(matching_frame) else "INVALID",
        "decoder": "pyrtcm",
        "raw_hex": matching_frame.hex().upper(),
        "decoded_field_count": len(fields),
        "fields": fields
    }


@app.get("/api/rtcm/messages")
def list_messages():

    if not RECORDING_FILE.exists():

        raise HTTPException(
            status_code=404,
            detail="Recording file not found"
        )

    frames = read_rtcm_frames(
        RECORDING_FILE
    )

    counts = {}

    for frame in frames:

        message_type = get_message_type(frame)

        if message_type is None:
            continue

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
            "count": counts[message_type]
        })

    return {
        "recording": RECORDING_FILE.name,
        "total_frames": len(frames),
        "messages": messages
    }


# =========================================================
# GET SPECIFIC MESSAGE
# =========================================================

@app.get("/api/rtcm/message/{message_type}")
def get_message(message_type: int):

    if not RECORDING_FILE.exists():

        raise HTTPException(
            status_code=404,
            detail="Recording file not found"
        )

    frames = read_rtcm_frames(
        RECORDING_FILE
    )

    matching_frame = None
    gps_week = None

    for frame in frames:

        current_type = get_message_type(frame)

        if current_type == 1019 and gps_week is None:
            gps_parsed = decode_frame(frame)

            if gps_parsed is not None and hasattr(gps_parsed, "DF076"):
                try:
                    gps_week = expand_gps_week(
                        int(getattr(gps_parsed, "DF076"))
                    )
                except (TypeError, ValueError):
                    pass

        if current_type == message_type:

            matching_frame = frame
            break

    if matching_frame is None:

        raise HTTPException(
            status_code=404,
            detail=(
                f"RTCM message "
                f"{message_type} not found"
            )
        )

    crc_valid = check_crc(
        matching_frame
    )

    parsed = decode_frame(
        matching_frame
    )

    fields = parsed_to_fields(
        parsed,
        gps_week=gps_week
    )

    return {
        "message_type": message_type,

        "description": MESSAGE_DESCRIPTIONS.get(
            message_type,
            "Unknown RTCM message"
        ),

        "raw_size": len(matching_frame),

        "crc": (
            "VALID"
            if crc_valid
            else "INVALID"
        ),

        "decoder": "pyrtcm",

        "raw_hex": matching_frame.hex().upper(),

        "decoded_field_count": len(fields),

        "fields": fields
    }


# =========================================================
# RECORDING INFO
# =========================================================

@app.get("/api/recording")
def recording_info():

    if not RECORDING_FILE.exists():

        raise HTTPException(
            status_code=404,
            detail="Recording file not found"
        )

    frames = read_rtcm_frames(
        RECORDING_FILE
    )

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

        "size_bytes":
            RECORDING_FILE.stat().st_size,

        "frame_count":
            len(frames),

        "message_count":
            len(counts),

        "crc_errors":
            crc_errors,

        "total_frame_bytes":
            total_bytes,

        "message_counts":
            counts
    }


# =========================================================
# HEALTH CHECK
# =========================================================

@app.get("/api/health")
def health():

    return {
        "status": "OK",
        "decoder": "pyrtcm",
        "recording_available":
            RECORDING_FILE.exists()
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
        "recording": RECORDING_FILE.name
    }
    


@app.get("/api/history/timeline")
def history_timeline(
    date: str,
    start_time: str = "00:00",
    end_time: str = "23:59",
    message_type: str = "",
    gap_seconds: int = 10,
):
    """
    Return timestamped RTCM frames for an IST date/time window.
    Gaps mean no valid RTCM frame was recorded during that interval.
    """
    try:
        start_local = datetime.fromisoformat(
            f"{date}T{start_time}:00+05:30"
        )
        end_local = datetime.fromisoformat(
            f"{date}T{end_time}:59.999999+05:30"
        )
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Use date=YYYY-MM-DD and times=HH:MM."
        )

    if end_local <= start_local:
        raise HTTPException(
            status_code=400,
            detail="End time must be after start time on the selected date."
        )

    if gap_seconds < 1 or gap_seconds > 3600:
        raise HTTPException(
            status_code=400,
            detail="gap_seconds must be between 1 and 3600."
        )

    start_utc = start_local.astimezone(timezone.utc)
    end_utc = end_local.astimezone(timezone.utc)
    selected_type = message_type.strip()

    rows = []
    all_window_rows = []
    all_types = set()

    timeline_files = {
        path.name: path
        for path in RECORDINGS_DIR.glob("*.timeline.jsonl")
    }

    # Include timeline sidecars for recordings stored in Supabase.
    for recording in list_supabase_recordings():
        filename = recording.get("name", "")
        if not filename.endswith(".bin"):
            continue

        timeline_name = Path(filename).with_suffix(".timeline.jsonl").name
        if timeline_name not in timeline_files:
            timeline_path = ensure_sidecar_local(timeline_name)
            if timeline_path is not None:
                timeline_files[timeline_name] = timeline_path

    for timeline_file in timeline_files.values():
        try:
            with timeline_file.open("r", encoding="utf-8") as source:
                for line in source:
                    try:
                        row = json.loads(line)
                        stamp = datetime.fromisoformat(
                            row["timestamp_utc"].replace("Z", "+00:00")
                        ).astimezone(timezone.utc)
                        mt = str(row.get("message_type", ""))
                        if mt:
                            all_types.add(mt)

                        if not (start_utc <= stamp <= end_utc):
                            continue

                        row["timestamp_utc"] = stamp.isoformat()
                        row["timestamp_ist"] = stamp.astimezone(
                            start_local.tzinfo
                        ).isoformat()

                        # Keep every valid frame for stream-gap calculations.
                        all_window_rows.append(row)

                        # Apply the message-type filter only to displayed records.
                        if selected_type and mt != selected_type:
                            continue
                        rows.append(row)
                    except (ValueError, TypeError, KeyError):
                        continue
        except OSError:
            continue

    rows.sort(key=lambda item: item["timestamp_utc"])
    all_window_rows.sort(key=lambda item: item["timestamp_utc"])

    counts = {}
    for row in rows:
        mt = str(row["message_type"])
        counts[mt] = counts.get(mt, 0) + 1

    gaps = []
    if all_window_rows:
        first = datetime.fromisoformat(all_window_rows[0]["timestamp_utc"])
        if (first - start_utc).total_seconds() >= gap_seconds:
            gaps.append({
                "start_utc": start_utc.isoformat(),
                "end_utc": first.isoformat(),
                "duration_seconds": round((first - start_utc).total_seconds(), 2),
                "description": "No valid RTCM frame recorded",
            })

        for previous, current in zip(all_window_rows, all_window_rows[1:]):
            a = datetime.fromisoformat(previous["timestamp_utc"])
            b = datetime.fromisoformat(current["timestamp_utc"])
            duration = (b - a).total_seconds()
            if duration >= gap_seconds:
                gaps.append({
                    "start_utc": a.isoformat(),
                    "end_utc": b.isoformat(),
                    "duration_seconds": round(duration, 2),
                    "description": "No valid RTCM frame recorded",
                })

        last = datetime.fromisoformat(all_window_rows[-1]["timestamp_utc"])
        if (end_utc - last).total_seconds() >= gap_seconds:
            gaps.append({
                "start_utc": last.isoformat(),
                "end_utc": end_utc.isoformat(),
                "duration_seconds": round((end_utc - last).total_seconds(), 2),
                "description": "No valid RTCM frame recorded",
            })
    elif (end_utc - start_utc).total_seconds() >= gap_seconds:
        gaps.append({
            "start_utc": start_utc.isoformat(),
            "end_utc": end_utc.isoformat(),
            "duration_seconds": round((end_utc - start_utc).total_seconds(), 2),
            "description": "No valid RTCM frame recorded in this time window",
        })

    return {
        "date_ist": date,
        "start_time_ist": start_time,
        "end_time_ist": end_time,
        "message_type_filter": selected_type or None,
        "gap_threshold_seconds": gap_seconds,
        "record_count": len(rows),
        "message_counts": counts,
        "message_types_seen_in_history_but_not_window": sorted(all_types - set(counts)),
        "gaps": gaps,
        "records": rows,
        "note": (
            "Only valid-CRC frames extracted by the existing receiver parser are indexed. "
            "A type not seen in this window is not proof that it was expected but missing."
        ),
    }


# TEMPORARY: Supabase connection test endpoint
@app.get("/api/supabase-test")
def supabase_connection_test():
    if supabase is None:
        return {"success": False, "message": "Supabase credentials are not configured."}

    try:
        supabase.storage.from_(SUPABASE_BUCKET).list()
        return {"success": True, "message": "Supabase bucket is accessible."}
    except Exception as exc:
        print(f"Supabase connection test failed: {exc}")
        return {"success": False, "message": "Supabase connection or bucket access failed."}
