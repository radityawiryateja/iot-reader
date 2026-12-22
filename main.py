import os
import re
import asyncio
from datetime import datetime, timezone

from dotenv import load_dotenv
from pyrogram import Client, filters, idle
from supabase import create_client, Client as SupabaseClient


# ============================================================
# LOAD ENV
# ============================================================

load_dotenv()

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = (
    os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    or os.getenv("SUPABASE_KEY")
)

API_ID = int(os.getenv("API_ID", "0"))
API_HASH = os.getenv("API_HASH")
GROUP_CHAT_ID = int(os.getenv("GROUP_CHAT_ID", "0"))

ESP32_BOT_USERNAME = (
    os.getenv("ESP32_BOT_USERNAME", "")
    .lstrip("@")
    .strip()
)


# ============================================================
# VALIDASI ENV
# ============================================================

if not SUPABASE_URL:
    raise ValueError("SUPABASE_URL wajib diisi di file .env")

if not SUPABASE_KEY:
    raise ValueError(
        "SUPABASE_SERVICE_ROLE_KEY atau SUPABASE_KEY wajib diisi di .env"
    )

if not API_ID:
    raise ValueError("API_ID wajib diisi di .env")

if not API_HASH:
    raise ValueError("API_HASH wajib diisi di .env")

if not GROUP_CHAT_ID:
    raise ValueError("GROUP_CHAT_ID wajib diisi di .env")

if not ESP32_BOT_USERNAME:
    raise ValueError("ESP32_BOT_USERNAME wajib diisi di .env")


# ============================================================
# SUPABASE
# ============================================================

supabase: SupabaseClient = create_client(SUPABASE_URL, SUPABASE_KEY)


# ============================================================
# PYROGRAM
# ============================================================

app = Client(
    "smartcity_session",
    api_id=API_ID,
    api_hash=API_HASH
)


# ============================================================
# COMMAND ESP32
# HARUS SAMA DENGAN COMMAND YANG DIDUKUNG ESP32
# ============================================================

COMMANDS = {
    "pintu": "/pintu",
    "jemuran": "/jemuran",
    "lampu_rumah": "/LampuRumah",
    "lampu_jalan": "/LampuJalan",
    # Aksi sesaat: ESP32 meneruskan BELL melalui Serial2 ke Wemos.
    "bel": "/Bel",
}

# Kolom yang merupakan perangkat (bukan sensor kondisi)
DEVICE_KEYS = ("pintu", "jemuran", "lampu_rumah", "lampu_jalan")


# ============================================================
# HELPER
# ============================================================

def now_utc():
    return datetime.now(timezone.utc).isoformat()


def update_device_command_completed(device, desired_state):
    """
    Menandai command sebagai completed
    setelah ESP32 benar-benar mengirim status.
    """
    try:
        return (
            supabase
            .table("device_commands")
            .update({
                "status": "completed",
                "completed_at": now_utc(),
            })
            .eq("device", device)
            .eq("desired_state", desired_state)
            .in_("status", ["sending", "sent"])
            .execute()
        )
    except Exception as e:
        print(f"[ERROR] Gagal update command {device}: {e}")
        return None


def fail_device_command(device, desired_state, reason):
    """
    Menandai command sebagai failed (ditolak ESP32).
    """
    try:
        return (
            supabase
            .table("device_commands")
            .update({
                "status": "failed",
                "error_message": reason,
            })
            .eq("device", device)
            .eq("desired_state", desired_state)
            .in_("status", ["sending", "sent"])
            .execute()
        )
    except Exception as e:
        print(f"[ERROR] Gagal menandai command {device} failed: {e}")
        return None


# ============================================================
# PARSE PESAN ESP32
# ============================================================

def is_rejection_jemuran(text: str) -> bool:
    """
    ESP32 menolak mengeluarkan jemuran saat hujan.
    Pesan: "Sedang hujan, jemuran tidak bisa dikeluarkan."
    """
    return "jemuran tidak bisa dikeluarkan" in text.lower()


def parse_esp32_message(text: str):
    """
    Membaca pesan status dari ESP32.

    Format event:
        Pintu DIBUKA / Pintu DITUTUP
        Jemuran DIKELUARKAN / Jemuran DITARIK
        Lampu Rumah MENYALA / MATI
        Lampu Jalan MENYALA / MATI
        Malam Tiba. Lampu jalan menyala otomatis.
        Pagi Tiba. Lampu jalan mati otomatis.
        Hujan turun / Hujan telah reda
        HUJAN! Jemuran ditarik otomatis.

    Format /status (pakai titik dua):
        Pintu: DIBUKA
        Lampu Jalan: MENYALA
        Kondisi: Gelap
        Cuaca: Hujan

    Pesan boot:
        Sistem Smart City ESP32 ONLINE!
    """

    updates = {}
    text = text.strip()

    # --------------------------------------------------------
    # BOOT: hardware reset -> semua output kembali mati.
    # Pesan /status dan event sensor menyusul setelahnya.
    # --------------------------------------------------------
    if "Sistem Smart City ESP32 ONLINE" in text:
        return {
            "pintu": False,
            "jemuran": False,
            "lampu_rumah": False,
            "lampu_jalan": False,
            "is_dark": False,
            "is_raining": False,
        }

    # --------------------------------------------------------
    # PERANGKAT (format event DAN format /status)
    # --------------------------------------------------------
    m = re.search(r"Pintu:?\s*(DIBUKA|DITUTUP)", text)
    if m:
        updates["pintu"] = m.group(1) == "DIBUKA"

    m = re.search(r"Jemuran:?\s*(DIKELUARKAN|DITARIK)", text)
    if m:
        updates["jemuran"] = m.group(1) == "DIKELUARKAN"

    m = re.search(r"Lampu Rumah:?\s*(MENYALA|MATI)", text)
    if m:
        updates["lampu_rumah"] = m.group(1) == "MENYALA"

    m = re.search(r"Lampu Jalan:?\s*(MENYALA|MATI)", text)
    if m:
        updates["lampu_jalan"] = m.group(1) == "MENYALA"

    # --------------------------------------------------------
    # SIANG / MALAM (otomatis -> lampu jalan ikut berubah)
    # --------------------------------------------------------
    if "Malam Tiba" in text:
        updates["is_dark"] = True
        updates["lampu_jalan"] = True

    elif "Pagi Tiba" in text:
        updates["is_dark"] = False
        updates["lampu_jalan"] = False

    # --------------------------------------------------------
    # HUJAN
    # --------------------------------------------------------
    if "Hujan turun" in text:
        updates["is_raining"] = True

    elif "Hujan telah reda" in text:
        updates["is_raining"] = False

    # --------------------------------------------------------
    # HUJAN -> JEMURAN DITARIK OTOMATIS
    # --------------------------------------------------------
    if "HUJAN! Jemuran ditarik otomatis" in text:
        updates["is_raining"] = True
        updates["jemuran"] = False

    # --------------------------------------------------------
    # KONDISI DARI /status
    # --------------------------------------------------------
    m = re.search(r"Kondisi:\s*(Gelap|Terang)", text)
    if m:
        updates["is_dark"] = m.group(1) == "Gelap"

    m = re.search(r"Cuaca:\s*(Hujan|Tidak hujan)", text)
    if m:
        updates["is_raining"] = m.group(1) == "Hujan"

    return updates


# ============================================================
# TELEGRAM -> SUPABASE
# ============================================================

@app.on_message(filters.chat(GROUP_CHAT_ID))
async def telegram_to_supabase(client, message):
    """
    Membaca pesan Telegram dari group.
    Hanya pesan dari ESP32_BOT_USERNAME yang boleh
    mengubah smart_city_state.
    """

    text = message.text or message.caption or ""

    if not text:
        return

    updates = parse_esp32_message(text)
    rejected = is_rejection_jemuran(text)

    if not updates and not rejected:
        return

    # --------------------------------------------------------
    # CEK PENGIRIM
    # --------------------------------------------------------
    sender = message.from_user

    if not sender:
        print("[WARN] Pesan memiliki sender kosong.")
        return

    sender_username = (sender.username or "").lstrip("@").lower()
    expected_username = ESP32_BOT_USERNAME.lstrip("@").lower()

    if sender_username != expected_username:
        print(
            f"[INFO] Status diabaikan. "
            f"Sender @{sender_username}, bukan @{expected_username}"
        )
        return

    # --------------------------------------------------------
    # PERINTAH DITOLAK ESP32 (jemuran saat hujan)
    # --------------------------------------------------------
    if rejected:
        fail_device_command(
            "jemuran",
            True,
            "Ditolak ESP32: sedang hujan."
        )
        print("[OK] Command jemuran ditolak ESP32 (hujan).")
        return

    # --------------------------------------------------------
    # UPDATE SUPABASE
    # --------------------------------------------------------
    try:
        (
            supabase
            .table("smart_city_state")
            .update(updates)
            .eq("id", 1)
            .execute()
        )

        # Selesaikan command yang hasilnya sesuai dengan status aktual
        for device, actual_state in updates.items():
            if device not in DEVICE_KEYS:
                continue
            update_device_command_completed(device, actual_state)

        print(f"[OK] ESP32 -> Supabase: {updates}")

    except Exception as e:
        print(f"[ERROR] Telegram -> Supabase: {e}")


# ============================================================
# DASHBOARD -> TELEGRAM
# ============================================================

async def process_dashboard_commands():
    """
    Dashboard -> device_commands -> Python Userbot -> Telegram -> ESP32
    """

    while True:

        try:
            result = (
                supabase
                .table("device_commands")
                .select("*")
                .eq("status", "pending")
                .order("created_at")
                .limit(5)
                .execute()
            )

            commands = result.data or []

            if not commands:
                await asyncio.sleep(0.5)
                continue

            for command in commands:

                command_id = command["id"]
                device = command["device"]
                desired = bool(command["desired_state"])

                print(f"[QUEUE] Command #{command_id} {device} -> {desired}")

                telegram_command = COMMANDS.get(device)

                if not telegram_command:
                    (
                        supabase
                        .table("device_commands")
                        .update({
                            "status": "failed",
                            "error_message": (
                                f"Device '{device}' tidak didukung ESP32."
                            )
                        })
                        .eq("id", command_id)
                        .execute()
                    )
                    print(f"[ERROR] Device tidak didukung: {device}")
                    continue

                # Bel adalah aksi sesaat: kirim /Bel tanpa suffix _on/_off.
                # ESP32 kemudian meneruskan "BELL\n" melalui Serial2 ke Wemos.
                if device == "bel":
                    telegram_command = f"{telegram_command}@{ESP32_BOT_USERNAME}"
                else:
                    suffix = "on" if desired else "off"
                    telegram_command = (
                        f"{telegram_command.lower()}_{suffix}@{ESP32_BOT_USERNAME}"
                    )

                # STATUS SENDING (klaim command agar tidak dobel)
                sending_result = (
                    supabase
                    .table("device_commands")
                    .update({"status": "sending"})
                    .eq("id", command_id)
                    .eq("status", "pending")
                    .execute()
                )

                try:
                    if not sending_result.data:
                        continue

                    sent = await app.send_message(
                        GROUP_CHAT_ID,
                        telegram_command
                    )

                    # Bel adalah aksi sesaat, bukan status ON/OFF.
                    # Setelah /Bel terkirim, ESP32 meneruskan BELL ke Wemos.
                    sent_update = {
                        "status": "completed" if device == "bel" else "sent",
                        "sent_at": now_utc(),
                        "telegram_message_id": sent.id,
                    }
                    if device == "bel":
                        sent_update["completed_at"] = now_utc()

                    (
                        supabase
                        .table("device_commands")
                        .update(sent_update)
                        .eq("id", command_id)
                        .eq("status", "sending")
                        .execute()
                    )

                    print(
                        f"[OK] Dashboard -> Telegram: "
                        f"{device} => {desired} via {telegram_command}"
                    )

                except Exception as send_error:
                    (
                        supabase
                        .table("device_commands")
                        .update({
                            "status": "failed",
                            "error_message": str(send_error),
                        })
                        .eq("id", command_id)
                        .execute()
                    )
                    print(
                        f"[ERROR] Telegram command "
                        f"{telegram_command}: {send_error}"
                    )

        except Exception as e:
            print(f"[ERROR] Queue dashboard: {e}")

        await asyncio.sleep(0.5)


# ============================================================
# START USERBOT
# ============================================================

async def main():

    await app.start()

    print()
    print("==============================================")
    print("       SMART CITY USERBOT ONLINE")
    print("==============================================")
    print()
    print(" Dashboard -> Supabase -> Telegram -> ESP32")
    print(" ESP32 -> Telegram -> Supabase -> Dashboard")
    print()
    print(f" Group ID       : {GROUP_CHAT_ID}")
    print(f" ESP32 Bot      : @{ESP32_BOT_USERNAME}")
    print()
    print(" Supported Commands:")
    print("   /pintu")
    print("   /jemuran")
    print("   /LampuRumah")
    print("   /LampuJalan")
    print("   /Bel       (ESP32 -> Serial2 -> Wemos)")
    print()
    print(" Wemos: traffic light otomatis dari ultrasonic + tombol lokal.")
    print("        Bel dibunyikan saat ESP32 menerima sinyal BELL.")
    print()
    print("==============================================")
    print()

    try:
        async for _ in app.get_dialogs():
            pass
        print("[OK] Telegram dialogs loaded.")
    except Exception as e:
        print(f"[WARN] get_dialogs: {e}")

    queue_task = asyncio.create_task(process_dashboard_commands())

    try:
        await idle()
    finally:
        print("[INFO] Menghentikan queue processor...")
        queue_task.cancel()

        try:
            await queue_task
        except asyncio.CancelledError:
            pass

        print("[INFO] Menghentikan Telegram client...")
        await app.stop()


# ============================================================
# RUN
# ============================================================

if __name__ == "__main__":
    app.run(main())
