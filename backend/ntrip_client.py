import base64
import os
import socket
import time
from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv()


class NTRIPClient:
    def __init__(self):
        self.host = os.getenv("NTRIP_HOST")
        self.port = int(os.getenv("NTRIP_PORT", "2101"))
        self.mountpoint = os.getenv("NTRIP_MOUNTPOINT")
        self.username = os.getenv("NTRIP_USERNAME")
        self.password = os.getenv("NTRIP_PASSWORD")

        # Reach RX location for NTRIP/VRS GGA.
        # User supplied coordinates were interpreted as:
        # Latitude  = 28.49066340 N
        # Longitude = 77.07938845 E
        self.latitude = 28.49066340
        self.longitude = 77.07938845

        self.socket = None
        self.running = False
        self.connected = False

        self.bytes_received = 0
        self.started_at = None
        self.pending_data = b""
        self.last_data_time = None
        self.max_idle_seconds = 30

        self.last_gga_time = 0
        self.gga_interval = 10

    # =========================================================
    # NMEA GGA
    # =========================================================

    def _decimal_to_nmea_lat(self, latitude):
        degrees = int(abs(latitude))
        minutes = (abs(latitude) - degrees) * 60
        direction = "N" if latitude >= 0 else "S"
        return f"{degrees:02d}{minutes:09.6f}", direction

    def _decimal_to_nmea_lon(self, longitude):
        degrees = int(abs(longitude))
        minutes = (abs(longitude) - degrees) * 60
        direction = "E" if longitude >= 0 else "W"
        return f"{degrees:03d}{minutes:09.6f}", direction

    def _build_gga(self):
        now = datetime.now(timezone.utc)

        time_string = (
            f"{now.hour:02d}"
            f"{now.minute:02d}"
            f"{now.second:02d}."
            f"{now.microsecond // 10000:02d}"
        )

        lat, lat_direction = self._decimal_to_nmea_lat(
            self.latitude
        )

        lon, lon_direction = self._decimal_to_nmea_lon(
            self.longitude
        )

        # GGA:
        # fix quality = 1 (GPS fix)
        # satellites = 10
        # HDOP = 1.0
        # altitude = 0.0 m
        sentence = (
            f"GPGGA,{time_string},"
            f"{lat},{lat_direction},"
            f"{lon},{lon_direction},"
            f"1,10,1.0,0.0,M,0.0,M,,"
        )

        checksum = 0

        for char in sentence:
            checksum ^= ord(char)

        return (
            f"${sentence}*{checksum:02X}\r\n"
        ).encode("ascii")

    def _send_gga_if_needed(self):
        if not self.socket or not self.connected:
            return

        now = time.time()

        if (
            now - self.last_gga_time
            < self.gga_interval
        ):
            return

        gga = self._build_gga()

        self.socket.sendall(gga)

        self.last_gga_time = now

    # =========================================================
    # CONNECT
    # =========================================================

    def connect(self):
        if not all([
            self.host,
            self.port,
            self.mountpoint,
            self.username,
            self.password
        ]):
            raise RuntimeError(
                "NTRIP configuration is incomplete. "
                "Check your .env file."
            )

        auth = base64.b64encode(
            f"{self.username}:{self.password}".encode()
        ).decode()

        request = (
            f"GET /{self.mountpoint} HTTP/1.0\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            f"User-Agent: NTRIP RTCM-Dashboard/1.0\r\n"
            f"Authorization: Basic {auth}\r\n"
            f"Ntrip-Version: Ntrip/1.0\r\n"
            f"Connection: keep-alive\r\n"
            f"\r\n"
        ).encode()

        self.socket = socket.create_connection(
            (self.host, self.port),
            timeout=15
        )

        self.socket.sendall(request)
        self.socket.settimeout(5)

        response = self.socket.recv(4096)

        if not response:
            self.close()
            raise RuntimeError(
                "NTRIP caster closed the connection."
            )

        if b"200 OK" not in response:
            self.close()
            raise RuntimeError(
                "NTRIP connection rejected:\n"
                + response.decode(
                    "latin1",
                    errors="replace"
                )
            )

        header_end = response.find(
            b"\r\n\r\n"
        )

        if header_end != -1:
            headers = response[
                :header_end + 4
            ]

            self.pending_data = response[
                header_end + 4:
            ]

        else:
            status_end = response.find(
                b"\r\n"
            )

            if status_end != -1:
                headers = response[
                    :status_end + 2
                ]

                self.pending_data = response[
                    status_end + 2:
                ]

            else:
                headers = response
                self.pending_data = b""

        self.connected = True
        self.running = True
        self.started_at = time.time()
        self.last_data_time = time.time()
        self.last_gga_time = 0

        # Send the first rover position immediately.
        self._send_gga_if_needed()

        return headers

    # =========================================================
    # READ
    # =========================================================

    def read(self, size=8192):
        if not self.socket or not self.connected:
            raise RuntimeError(
                "NTRIP client is not connected."
            )

        try:
            # Periodically provide rover position to
            # the NTRIP caster for VRS/network corrections.
            self._send_gga_if_needed()

            if self.pending_data:
                data = self.pending_data[:size]

                self.pending_data = (
                    self.pending_data[size:]
                )

            else:
                data = self.socket.recv(size)

            if data:
                self.bytes_received += len(data)
                self.last_data_time = time.time()

                return data

            self.connected = False
            self.running = False

            raise RuntimeError(
                "NTRIP caster closed the RTCM stream."
            )

        except socket.timeout:
            if (
                self.last_data_time is not None
                and
                time.time()
                - self.last_data_time
                >= self.max_idle_seconds
            ):
                self.connected = False
                self.running = False

                raise RuntimeError(
                    "NTRIP RTCM stream timed out after "
                    f"{self.max_idle_seconds} seconds "
                    "without receiving data."
                )

            return None

    # =========================================================
    # CLOSE
    # =========================================================

    def close(self):
        self.running = False
        self.connected = False

        if self.socket:
            try:
                self.socket.close()
            except Exception:
                pass

        self.socket = None
        self.pending_data = b""


ntrip_client = NTRIPClient()