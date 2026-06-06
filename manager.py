import json
import os
import subprocess
import time
import sys
import signal
from datetime import datetime

# Configuration
BOTS_CONFIG_FILE = "bots_config.json"
MAIN_SCRIPT = "main.py"
PYTHON_EXECUTABLE = sys.executable  # Use the same python interpreter

processes = {}


def load_bots_config():
    """Load bot configurations"""
    if os.path.exists(BOTS_CONFIG_FILE):
        try:
            with open(BOTS_CONFIG_FILE, "r") as f:
                return json.load(f)
        except Exception as e:
            print(f"❌ Error loading bots config: {e}")
    return {}


def start_bot(bot_id, config):
    """Start a single bot process"""
    token = config.get("token")
    if not token:
        print(f"⚠️ Skipping bot {bot_id}: No token found")
        return None

    print(f"🚀 Starting Bot: {config.get('shop_name', bot_id)} ({bot_id})")

    # Prepare environment
    env = os.environ.copy()
    env["BOT_TOKEN"] = token
    env["SHOP_NAME"] = config.get("shop_name", "Shein Shop")
    env["SUPPORT_USERNAME"] = config.get("support_username", "Support")
    env["LAUNCHED_BY_MANAGER"] = "1"  # Marker for Main Script

    # Admin IDs handling
    admin_ids = config.get("admin_ids", [])
    if isinstance(admin_ids, list):
        env["ADMIN_IDS"] = ",".join(map(str, admin_ids))

    # Start process
    try:
        # Popen allows us to keep track of the process without blocking
        proc = subprocess.Popen(
            [PYTHON_EXECUTABLE, MAIN_SCRIPT], env=env, cwd=os.getcwd()
        )
        return proc
    except Exception as e:
        print(f"❌ Failed to start bot {bot_id}: {e}")
        return None


def main():
    # Enforce CWD to script directory
    script_dir = os.path.dirname(os.path.abspath(__file__))
    os.chdir(script_dir)

    # Setup File Logging
    log_file = open("manager.log", "a", encoding="utf-8")
    sys.stdout = log_file
    sys.stderr = log_file

    # Also print to original stdout (console) if possible, or just log
    # For simplicity, we just redirect everything to log file so user can check it
    # But for manual run, we want console output.
    # Let's use a simpler approach: Print to both?
    # Or just tell user to check manager.log

    print(f"[{datetime.now()}] 🤖 Multihost Bot Manager Starting...")
    print(f"[{datetime.now()}] 📂 Working Directory: {script_dir}")

    config = load_bots_config()
    if not config:
        print(f"[{datetime.now()}] ⚠️ No bots found in bots_config.json!")
        # We don't exit, maybe the user sets EXTRA_BOTS in the service file

    # Start all bots from config
    for bot_id, bot_data in config.items():
        if bot_data.get("status") == "OFF":
            print(f"[{datetime.now()}] Skipping OFF bot: {bot_id}")
            continue

        p = start_bot(bot_id, bot_data)
        if p:
            processes[bot_data.get("token")] = p

    # Also check for EXTRA_BOTS env var (for one-off additions via VPS config)
    extra_bots = os.getenv("EXTRA_BOTS", "")
    if extra_bots:
        print(f"➕ Found EXTRA_BOTS env: {extra_bots}")
        # Logic to parse simple comma lists could go here if needed,
        # but main.py handles auto-registration, so we might just need to launch
        # one process with that ENV and let it register itself?
        # Actually, the cleaner way is to let the user define everything in config.
        # But if they put it in ENV, we should probably launch a process for it.
        # For now, let's stick to the config file as the source of truth.
        pass

    print(f"[{datetime.now()}] ✅ Manager running {len(processes)} bots.")
    print("Press Ctrl+C to stop all bots.")

    try:
        while True:
            # 1. Check for zombie processes
            for token, proc in list(processes.items()):
                if proc.poll() is not None:
                    print(
                        f"[{datetime.now()}] ⚠️ Bot process exited (Token: ...{token[-5:]}) - Exit Code: {proc.returncode}"
                    )
                    # Remove from tracking
                    del processes[token]

            # 2. Reload config to check for NEW bots
            current_config = load_bots_config()

            for bot_id, bot_data in current_config.items():
                token = bot_data.get("token")
                status = bot_data.get("status", "ON")

                if not token:
                    continue

                # If bot is ON and not currently running, start it
                if status == "ON" and token not in processes:
                    print(f"[{datetime.now()}] 🆕 New bot detected in config: {bot_id}")
                    p = start_bot(bot_id, bot_data)
                    if p:
                        processes[token] = p

                # Optional: If bot is turned OFF, we could kill it, but let's be safe for now
                # and only handle startup.

            sys.stdout.flush()  # Ensure logs are written
            time.sleep(10)  # Check every 10 seconds

    except KeyboardInterrupt:
        print(f"[{datetime.now()}] \n🛑 Stopping all bots...")
        for proc in processes.values():
            proc.terminate()
        sys.exit(0)


if __name__ == "__main__":
    main()
