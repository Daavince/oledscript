
import configparser
import logging
import time
import threading
import socket
import math
from pathlib import Path
import requests
from PIL import Image

CONFIG_FILES = [
    "/home/pi/oledscript/oledstatuspi.conf",
    "/home/pi/oledscript/oledstatuspi.local.conf",
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

logger = logging.getLogger("oled2telegram")
config = configparser.ConfigParser()
config.read(CONFIG_FILES)
BOT_TOKEN = config["telegram"]["bot_token"]
CHAT_ID = str(config["telegram"]["bot_chatID"])
IMAGE_PATH = Path(config["telegram"]["ImageFilePath"])
OUTPUT_PATH = Path(config["telegram"]["ImageFilePathOut"])
CODEWORD = config["telegram"]["CODEWORD"]
API_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"
RETRY_DELAY = 5

COUNTDOWN_PATH = Path("/dev/shm/remotepinoccountdown")
SYNC_LOCAL = Path("/home/pi") / ("rpi-config-" + socket.gethostname().split(".")[0].lower()) / "sync.local.conf"
countdown_lock = threading.Lock()
countdown_deadline = 0.0


def set_countdown(enabled):
    global countdown_deadline
    duration = 0
    if enabled:
        settings = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=("#",))
        settings.read(CONFIG_FILES[0])
        duration = max(0, settings.getint("remote-pinoc", "remote-pinoc-temp-livetime", fallback=10)) * 60
    with countdown_lock:
        countdown_deadline = time.monotonic() + duration if duration else 0.0
        COUNTDOWN_PATH.write_text(str(duration))


def countdown_worker():
    while True:
        try:
            with countdown_lock:
                remaining = max(0, math.ceil(countdown_deadline - time.monotonic()))
                if remaining > 0 or not COUNTDOWN_PATH.exists() or COUNTDOWN_PATH.read_text().strip() != "0":
                    COUNTDOWN_PATH.write_text(str(remaining))
        except OSError as exc:
            logger.warning("Countdown update failed: %s", type(exc).__name__)
        time.sleep(1)


def handle_pinoc_command(text, message_date):
    settings = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=("#",))
    settings.read(SYNC_LOCAL)
    trigger = settings.get("remote-pinoc", "TriggerWord", fallback="").strip().casefold()
    if not trigger:
        return False
    command = text.strip().casefold()
    if command not in (trigger + " on", trigger + " off"):
        return False
    enabled = command.endswith(" on")
    age = time.time() - message_date
    if age < -30 or age > (300 if enabled else 86400):
        logger.info("Expired remote PINOC command ignored")
        return True
    set_countdown(enabled)
    logger.info("Remote PINOC temporary live mode: %s", "ON" if enabled else "OFF")
    return True


session = requests.Session()

def telegram_request(method, endpoint, **kwargs):
    response = session.request(
        method,
        f"{API_URL}/{endpoint}",
        timeout=kwargs.pop("timeout", (10, 30)),
        **kwargs,
    )
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError(
            f"Telegram API error: {result.get('error_code', 'unknown')}"
        )
    return result
communication_config = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=("#",))
communication_config.read(CONFIG_FILES[0])
COMMUNICATION_URL = communication_config["telegram"]["CommunicationURL"].rstrip("/")
COMMUNICATION_POLL_SECONDS = communication_config.getint("telegram", "CommunicationPollSeconds")
COMMUNICATION_TOKEN_FILE = Path(communication_config["telegram"]["CommunicationTokenFile"])
DEVICE_ID = socket.gethostname().split(".")[0].lower()


def communication_request(method, endpoint, **kwargs):
    token = COMMUNICATION_TOKEN_FILE.read_text().strip()
    if not token:
        raise ValueError("Communication token missing")
    headers = {"Authorization": "Bearer " + token, "X-Device-ID": DEVICE_ID}
    response = session.request(method, COMMUNICATION_URL + endpoint, headers=headers, timeout=(5, 10), **kwargs)
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError("Communication API error")
    return result


def get_messages():
    return communication_request("GET", "/messages")["messages"]


def ack_message(message_id):
    communication_request("POST", "/ack", json={"id": message_id})


def send_image():
    with Image.open(IMAGE_PATH) as image:
        background = Image.new("RGB", (256, 130), (0, 0, 0))
        background.paste(image.convert("RGB"), (64, 1))
        background.save(OUTPUT_PATH)
    for attempt in range(1, 4):
        try:
            with OUTPUT_PATH.open("rb") as photo:
                telegram_request("POST", "sendPhoto", data={"chat_id": CHAT_ID}, files={"photo": photo}, timeout=(10, 60))
            logger.info("OLED image sent successfully")
            return
        except requests.RequestException as exc:
            logger.warning("Photo upload attempt %d/3 failed: %s", attempt, type(exc).__name__)
            if attempt == 3:
                raise
            time.sleep(5)

def main():
    set_countdown(False)
    threading.Thread(target=countdown_worker, daemon=True).start()
    logger.info("Starting Telegram bot; waiting for OLED image")
    started = time.time()
    deadline = started + 60
    startup_sent = False
    while time.time() < deadline:
        try:
            if IMAGE_PATH.stat().st_mtime >= started:
                with Image.open(IMAGE_PATH) as image:
                    image.verify()
                send_image()
                startup_sent = True
                logger.info("Startup OLED image delivered")
                break
        except (OSError, ValueError, requests.RequestException, RuntimeError) as exc:
            logger.warning("Startup OLED image not ready: %s", type(exc).__name__)
        time.sleep(2)
    if not startup_sent:
        logger.warning("Startup OLED image not delivered within readiness window")
    processed_id = None
    while True:
        try:
            messages = get_messages()
            for message in messages:
                message_id = int(message["id"])
                if message_id != processed_id:
                    text = message["text"]
                    message_date = int(message["message_date"])
                    age = time.time() - message_date
                    if -30 <= age <= 86400:
                        if not handle_pinoc_command(text, message_date):
                            if CODEWORD and CODEWORD in text:
                                logger.info("Authorized codeword received")
                                send_image()
                    processed_id = message_id
                ack_message(message_id)
                processed_id = None
            time.sleep(COMMUNICATION_POLL_SECONDS)
        except (requests.RequestException, ValueError, RuntimeError, KeyError, TypeError, OSError, configparser.Error) as exc:
            logger.warning("Communication polling error: %s", type(exc).__name__)
            time.sleep(RETRY_DELAY)


if __name__ == "__main__":
    main()
