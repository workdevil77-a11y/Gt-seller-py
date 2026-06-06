"""
MULTI-BOT COUPON MANAGEMENT SYSTEM

ARCHITECTURE:
=============
1. INDEPENDENT BOT INSTANCES:
   - Each bot runs in a separate Railway service (separate process)
   - Each bot has its own DATA_FILE: bot_data_<hash>.json
   - Each bot has its own configuration in bots_config.json
   - Restarting one bot does NOT affect other bots
   - Each bot's data (orders, users, stock) is completely isolated

2. SHARED CODEBASE:
   - All bots use the same main.py code
   - Code updates in main.py reflect on ALL bots
   - Bots_config.json is shared (read-only for most operations)
   - Super admin can manage all bots from any bot instance

3. AUTO-DETECTION:
   - When a bot starts, it auto-detects its token
   - If token not in bots_config.json, it auto-registers
   - Each bot automatically uses its own data file

4. SUPER ADMIN FEATURES:
   - View all bots' data (sales/stock reports)
   - Create new bots via Telegram
   - Turn bots ON/OFF
   - Manage all bots from one place
"""

import json
import os
import requests
import asyncio
import time
import zipfile
import qrcode
import io
import re
import hashlib
from datetime import datetime
from telegram import (
    Update,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
    CallbackQueryHandler,
    JobQueue,
)

# ================= CONFIG =================
# Try to get from ENV (Railway), else use hardcoded (Local)
BOT_TOKEN = os.getenv("BOT_TOKEN", "8319918967:AAH7pEC33CokBRNdvjfNe4XgESgxqOFng5I")

# Defined super admin
SUPER_ADMIN_ID = 8409781099

admin_env = os.getenv("ADMIN_IDS")
if admin_env:
    try:
        ADMIN_IDS = [int(x.strip()) for x in admin_env.split(",")]
    except:
        ADMIN_IDS = [7200333065]
else:
    ADMIN_IDS = [7200333065]

# CRITICAL: Always ensure Super Admin is in ADMIN_IDS
if SUPER_ADMIN_ID not in ADMIN_IDS:
    ADMIN_IDS.append(SUPER_ADMIN_ID)

SHOP_NAME = os.getenv("SHOP_NAME", "Shein Coupon Shop")
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "Aayushmaann")

# UPI CONFIG
UPI_ID = os.getenv("UPI_ID", "Ayushmaantrust@upi")

# BACKUP BOT CONFIG
BACKUP_BOT_TOKEN = "8576475682:AAHIpzZCgU4YQCCrtnLCz5EX9PH2KkxJ6gA"
BACKUP_CHAT_ID = ADMIN_IDS[0]

# Initial services with quantity-based pricing
SERVICES = {
    "500": {
        "name": "500 Pe 500",
        "price": 8,  # Default price (backward compatibility)
        "pricing": [{"min_qty": 1, "max_qty": 100, "price": 8}],
        "stock": [],
    },
    "1000": {
        "name": "1000 Pe 1000",
        "price": 30,
        "pricing": [{"min_qty": 1, "max_qty": 100, "price": 30}],
        "stock": [],
    },
    "2000": {
        "name": "2000 Pe 2000",
        "price": 37,
        "pricing": [{"min_qty": 1, "max_qty": 100, "price": 37}],
        "stock": [],
    },
    "4000": {
        "name": "4000 Pe 4000",
        "price": 90,
        "pricing": [{"min_qty": 1, "max_qty": 100, "price": 102}],
        "stock": [],
    },
}

# ================= GLOBALS =================
user_state = {}
orders = {}
order_counter = 1
all_users = set()
redeemed_coupons = {}
backup_counter = 0
payment_proofs = {}  # Store payment proofs
support_tickets = (
    {}
)  # Store support tickets: {ticket_id: {'user_id': int, 'message_id': int, 'admin_message_id': int}}
blocked_users = set()  # Store blocked user IDs
bot_status = "ON"  # Bot status: ON or OFF
bot_requests = (
    {}
)  # Store bot requests from user admins: {request_id: {'user_id': int, 'bot_token': str, 'shop_name': str, 'support_username': str, 'admin_id': int, 'upi_id': str, 'status': 'pending', 'timestamp': str}}
bot_request_counter = 1  # Counter for bot requests


# ================= BACKUP SYSTEM =================
def create_zip_backup():
    """Create ZIP backup of all data"""
    global backup_counter

    try:
        # Create backup directory
        backup_dir = "backups"
        if not os.path.exists(backup_dir):
            os.makedirs(backup_dir)

        # Create timestamp
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_counter += 1

        # Save current data
        save_data()

        # Files to include in backup
        files_to_backup = []
        if os.path.exists(DATA_FILE):
            files_to_backup.append(DATA_FILE)

        if os.path.exists(BOTS_CONFIG_FILE):
            files_to_backup.append(BOTS_CONFIG_FILE)

        # Include all bot data files
        for f in os.listdir("."):
            if f.startswith("bot_data_") and f.endswith(".json"):
                files_to_backup.append(f)

        # Create backup info file
        backup_info = {
            "timestamp": datetime.now().isoformat(),
            "total_users": len(all_users),
            "total_orders": len(orders),
            "services": {
                k: {
                    "name": v["name"],
                    "stock_count": len(v["stock"]),
                    "price": v["price"],
                }
                for k, v in SERVICES.items()
            },
            "backup_number": backup_counter,
        }

        info_file = f"{backup_dir}/backup_info_{timestamp}.json"
        with open(info_file, "w") as f:
            json.dump(backup_info, f, indent=2)
        files_to_backup.append(info_file)

        # Create ZIP file
        zip_filename = f"{backup_dir}/shein_bot_backup_{timestamp}.zip"
        with zipfile.ZipFile(zip_filename, "w", zipfile.ZIP_DEFLATED) as zipf:
            for file in files_to_backup:
                if os.path.exists(file):
                    zipf.write(file, os.path.basename(file))

        # Cleanup temp files
        if os.path.exists(info_file):
            os.remove(info_file)

        print(f"✅ Backup created: {zip_filename}")
        return zip_filename

    except Exception as e:
        print(f"❌ Backup error: {e}")
        return None


async def send_backup_to_bot():
    """Send backup to backup bot"""
    try:
        zip_file = create_zip_backup()
        if not zip_file:
            return False

        # Send via backup bot - try all admin IDs
        bot_url = f"https://api.telegram.org/bot{BACKUP_BOT_TOKEN}/sendDocument"

        success = False
        last_error = None

        # Try sending to all admins until one works
        for admin_id in ADMIN_IDS:
            try:
                with open(zip_file, "rb") as file:
                    files = {"document": (os.path.basename(zip_file), file)}
                    data = {"chat_id": admin_id}

                    response = requests.post(
                        bot_url, data=data, files=files, timeout=30
                    )
                    result = response.json()

                    if result.get("ok"):
                        print(f"✅ Backup sent to backup bot (admin: {admin_id})")
                        success = True
                        break
                    else:
                        last_error = result
                        # If chat not found, try next admin
                        if (
                            result.get("error_code") == 400
                            and "chat not found"
                            in result.get("description", "").lower()
                        ):
                            print(
                                f"⚠️ Chat not found for admin {admin_id}, trying next..."
                            )
                            continue
                        else:
                            print(f"⚠️ Error for admin {admin_id}: {result}")

            except Exception as e:
                print(f"⚠️ Exception sending to admin {admin_id}: {e}")
                last_error = {"error": str(e)}
                continue

        # Delete local backup after sending (optional)
        if success:
            try:
                os.remove(zip_file)
            except:
                pass
            return True
        else:
            print(f"❌ Failed to send backup to any admin: {last_error}")
            return False

    except Exception as e:
        print(f"❌ Error sending backup: {e}")
        return False


async def auto_backup_task(context: ContextTypes.DEFAULT_TYPE):
    """Auto backup task every 5 minutes"""
    print("🔄 Running auto backup...")
    await send_backup_to_bot()


# ================= ULTRA-FAST BROADCAST =================
async def ultra_broadcast_send(bot, user_id, message):
    """Ultra-fast single message sender"""
    try:
        await bot.send_message(chat_id=user_id, text=message, parse_mode="Markdown")
        return True
    except:
        return False


# ================= DATA SAVING/LOADING =================
DATA_FILE = "bot_data.json"
BOTS_CONFIG_FILE = "bots_config.json"  # Master config for all bots

# Master bots configuration
BOTS_CONFIG = (
    {}
)  # {bot_id: {token, shop_name, support_username, admin_ids, upi_id, status, created_at}}


def load_bots_config():
    """Load master bots configuration and auto-register current bot if not exists"""
    global BOTS_CONFIG, DATA_FILE

    # Load existing config - CRITICAL: Preserve all existing bots
    if os.path.exists(BOTS_CONFIG_FILE):
        try:
            with open(BOTS_CONFIG_FILE, "r") as f:
                loaded_config = json.load(f)
            # CRITICAL: Preserve all loaded bots, don't overwrite
            BOTS_CONFIG = loaded_config.copy()
            print(f"✅ Loaded {len(BOTS_CONFIG)} bot configurations (all preserved)")
        except Exception as e:
            print(f"❌ Error loading bots config: {e}")
            BOTS_CONFIG = {}
    else:
        BOTS_CONFIG = {}

    # Generate bot ID from token hash
    bot_id_hash = hashlib.md5(BOT_TOKEN.encode()).hexdigest()[:12]
    current_bot_id = f"bot_{bot_id_hash}"

    # Check if current bot token already exists in config
    bot_exists = False
    existing_bot_id = None
    for bid, config in BOTS_CONFIG.items():
        if config.get("token") == BOT_TOKEN:
            bot_exists = True
            existing_bot_id = bid
            break

    # Auto-register current bot if not exists
    if not bot_exists:
        # Get configuration from environment variables
        admin_env = os.getenv("ADMIN_IDS")
        if admin_env:
            try:
                # Handle spaces and potential integer conversion errors
                admin_ids = [int(x.strip()) for x in admin_env.split(",") if x.strip()]
            except:
                admin_ids = ADMIN_IDS
        else:
            admin_ids = ADMIN_IDS

        # Ensure Super Admin is always in the list
        if SUPER_ADMIN_ID not in admin_ids:
            admin_ids.append(SUPER_ADMIN_ID)

        shop_name = os.getenv("SHOP_NAME", SHOP_NAME)
        support_username = os.getenv("SUPPORT_USERNAME", SUPPORT_USERNAME)
        upi_id = os.getenv("UPI_ID", UPI_ID)

        # Generate data file name for this bot
        data_file = f"bot_data_{bot_id_hash}.json"

        # Add to config
        BOTS_CONFIG[current_bot_id] = {
            "token": BOT_TOKEN,
            "shop_name": shop_name,
            "support_username": support_username,
            "admin_ids": admin_ids,
            "upi_id": upi_id,
            "status": "ON",
            "created_at": datetime.now().isoformat(),
            "data_file": data_file,
        }

        # Update DATA_FILE global to use bot-specific file
        DATA_FILE = data_file

        # Initialize data file if doesn't exist
        if not os.path.exists(data_file):
            # Create empty data structure
            initial_data = {
                "orders": {},
                "services": SERVICES.copy(),
                "all_users": [],
                "order_counter": 1,
                "redeemed_coupons": {},
                "payment_proofs": {},
                "support_tickets": {},
                "blocked_users": [],
                "bot_status": "ON",
                "last_backup": datetime.now().isoformat(),
            }
            with open(data_file, "w") as f:
                json.dump(initial_data, f, indent=2, default=str)
            print(f"✅ Created new data file: {data_file}")

        save_bots_config()
        print(f"✅ Auto-registered new bot instance: {current_bot_id}")
        print(f"   📦 Shop: {shop_name}")
        print(f"   🆔 Bot ID: {current_bot_id}")
        print(f"   📁 Data File: {data_file}")
    else:
        # Use existing bot config
        existing_config = BOTS_CONFIG[existing_bot_id]
        DATA_FILE = existing_config.get("data_file", DATA_FILE)
        print(f"✅ Using existing bot instance: {existing_bot_id}")
        print(f"   📁 Data File: {DATA_FILE}")

    # ================= EXTRA BOTS FROM ENV =================
    # This allows persistence of other bots even on ephemeral filesystems like Railway
    extra_bots_env = os.getenv("EXTRA_BOTS", "")
    if extra_bots_env:
        try:
            tokens = [t.strip() for t in extra_bots_env.split(",") if t.strip()]
            for token in tokens:
                try:
                    # Token format: 123456789:ABC...
                    # Bot ID is usually 'bot_' + string ID prefix
                    token_parts = token.split(":")
                    if len(token_parts) < 2:
                        continue

                    ext_bot_id_raw = token_parts[0]
                    ext_bot_id = f"bot_{hashlib.md5(token.encode()).hexdigest()[:12]}"

                    # Only add if not already in config (to avoid overwriting live status updates)
                    if ext_bot_id not in BOTS_CONFIG:
                        ext_bot_hash = hashlib.md5(token.encode()).hexdigest()[:12]
                        ext_data_file = f"bot_data_{ext_bot_hash}.json"

                        BOTS_CONFIG[ext_bot_id] = {
                            "token": token,
                            "shop_name": f"Extra Bot {ext_bot_id_raw}",
                            "support_username": SUPPORT_USERNAME,
                            "admin_ids": ADMIN_IDS,  # Default admin IDs
                            "status": "ON",
                            "created_at": datetime.now().isoformat(),
                            "data_file": ext_data_file,
                            "is_extra": True,  # Marker
                        }
                        print(f"➕ Added Extra Bot from ENV: {ext_bot_id}")
                except Exception as e:
                    print(f"⚠️ Error parsing Extra Bot token: {e}")

            # Save merged config
            save_bots_config()

        except Exception as e:
            print(f"❌ Error processing EXTRA_BOTS: {e}")


def save_bots_config():
    """
    Save master bots configuration with conflict prevention.

    IMPORTANT: Each bot instance is INDEPENDENT:
    - Each bot has its own DATA_FILE (bot_data_<hash>.json)
    - Each bot runs in separate Railway service (separate process)
    - Restarting one bot does NOT affect others
    - Code updates (main.py) reflect on ALL bots (same codebase)

    PROTECTION: This function NEVER deletes existing bots, only adds/updates current bot.
    """
    import time

    max_retries = 3
    retry_delay = 0.3

    for attempt in range(max_retries):
        try:
            # Read current config first to merge (prevent overwriting other bots' updates)
            current_config = {}
            if os.path.exists(BOTS_CONFIG_FILE):
                try:
                    with open(BOTS_CONFIG_FILE, "r") as f:
                        current_config = json.load(f)
                except:
                    pass

            # CRITICAL: Merge strategy - NEVER delete existing bots
            # Only update/add current bot's config, preserve all other bots
            for bot_id, bot_config in BOTS_CONFIG.items():
                # Only update if this is the current bot's config
                # This prevents accidental deletion of other bots
                current_config[bot_id] = bot_config

            # Write merged config (all bots preserved)
            with open(BOTS_CONFIG_FILE, "w") as f:
                json.dump(current_config, f, indent=2, default=str)
                f.flush()
                try:
                    os.fsync(f.fileno())  # Force write to disk (Unix/Linux)
                except:
                    pass  # Windows compatibility

            # Update global BOTS_CONFIG to match saved config (preserve all bots)
            BOTS_CONFIG.update(current_config)

            print(f"✅ Bots config saved: {len(BOTS_CONFIG)} bots (all bots preserved)")
            return
        except Exception as e:
            if attempt < max_retries - 1:
                time.sleep(retry_delay)
                continue
            print(f"❌ Error saving bots config: {e}")


def save_data():
    """Save all bot data to file"""
    global support_tickets, bot_status
    try:
        data = {
            "orders": orders,
            "services": SERVICES,
            "all_users": list(all_users),
            "order_counter": order_counter,
            "redeemed_coupons": redeemed_coupons,
            "payment_proofs": payment_proofs,
            "support_tickets": support_tickets,
            "blocked_users": list(blocked_users),
            "bot_status": bot_status,
            "last_backup": datetime.now().isoformat(),
        }
        with open(DATA_FILE, "w") as f:
            json.dump(data, f, indent=2, default=str)
        print(f"✅ Data saved to {DATA_FILE}")
    except Exception as e:
        print(f"❌ Error saving data: {e}")


def load_bot_data_from_file(data_file_path):
    """Load bot data from a specific file"""
    try:
        if os.path.exists(data_file_path):
            with open(data_file_path, "r") as f:
                return json.load(f)
    except Exception as e:
        print(f"❌ Error loading data from {data_file_path}: {e}")
    return None


def load_data():
    """Load bot data from file"""
    global orders, SERVICES, all_users, order_counter, redeemed_coupons, payment_proofs, support_tickets, blocked_users, bot_status

    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r") as f:
                data = json.load(f)

            orders = data.get("orders", {})

            saved_services = data.get("services", {})

            # First, update existing predefined services
            for key in list(SERVICES.keys()):
                if key in saved_services:
                    SERVICES[key]["stock"] = saved_services[key].get("stock", [])
                    SERVICES[key]["price"] = saved_services[key].get(
                        "price", SERVICES[key].get("price", SERVICES[key]["price"])
                    )
                    # Load pricing if exists, otherwise keep default
                    if "pricing" in saved_services[key]:
                        SERVICES[key]["pricing"] = saved_services[key]["pricing"]
                    elif "pricing" not in SERVICES[key]:
                        # If pricing doesn't exist, create default from price
                        SERVICES[key]["pricing"] = [
                            {
                                "min_qty": 1,
                                "max_qty": 100,
                                "price": SERVICES[key]["price"],
                            }
                        ]

            # Then, load all dynamically created categories (not in predefined SERVICES)
            for key, service_data in saved_services.items():
                if key not in SERVICES:
                    # This is a dynamically created category, load it
                    SERVICES[key] = {
                        "name": service_data.get("name", key),
                        "price": service_data.get("price", 0),
                        "pricing": service_data.get(
                            "pricing",
                            [
                                {
                                    "min_qty": 1,
                                    "max_qty": 100,
                                    "price": service_data.get("price", 0),
                                }
                            ],
                        ),
                        "stock": service_data.get("stock", []),
                    }

            all_users = set(data.get("all_users", []))
            order_counter = data.get("order_counter", 1)
            redeemed_coupons = data.get("redeemed_coupons", {})
            payment_proofs = data.get("payment_proofs", {})
            support_tickets = data.get("support_tickets", {})
            blocked_users = set(data.get("blocked_users", []))
            bot_status = data.get("bot_status", "ON")

            print(
                f"✅ Data loaded: {len(all_users)} users, {len(orders)} orders, {len(support_tickets)} support tickets, {len(blocked_users)} blocked users, Bot Status: {bot_status}"
            )

        except Exception as e:
            print(f"❌ Error loading data: {e}")
    else:
        print("⚠️ No data file found, starting with default data")


# ================= KEYBOARDS =================
USER_MENU = ReplyKeyboardMarkup(
    [
        [KeyboardButton("🛒 Buy Coupon"), KeyboardButton("📜 History")],
        [KeyboardButton("📞 Support")],
    ],
    resize_keyboard=True,
)

# SUPER ADMIN ID
SUPER_ADMIN_ID = 8409781099


def get_admin_menu(user_id):
    """Get dynamic admin menu based on privileges"""
    buttons = [
        [KeyboardButton("📦 Add Coupons"), KeyboardButton("📊 View Stock")],
        [KeyboardButton("🔄 Redeem Coupon"), KeyboardButton("💰 Change Prices")],
        [KeyboardButton("📢 Broadcast"), KeyboardButton("🔍 View Proofs")],
        [KeyboardButton("💬 Reply to Ticket"), KeyboardButton("🚫 Block User")],
        [KeyboardButton("✅ Unblock User"), KeyboardButton("✏️ Change UPI")],
        [KeyboardButton("➕ Add New Category"), KeyboardButton("🗑️ Delete Category")],
        [KeyboardButton("📜 Sold Coupons")],
    ]

    # Bot ON/OFF button - show current status
    if bot_status == "ON":
        buttons.append([KeyboardButton("🔴 Bot OFF")])
    else:
        buttons.append([KeyboardButton("🟢 Bot ON")])

    # Only show Sales Report to Super Admin
    if user_id == SUPER_ADMIN_ID:
        buttons.append(
            [KeyboardButton("📊 Sales Report"), KeyboardButton("📋 Stock Report")]
        )
        buttons.append(
            [KeyboardButton("🤖 Manage Bots"), KeyboardButton("➕ Create New Bot")]
        )
        buttons.append(
            [KeyboardButton("📥 Export Coupons"), KeyboardButton("📥 Restore Data")]
        )

    return ReplyKeyboardMarkup(buttons, resize_keyboard=True)


CANCEL_KEYBOARD = ReplyKeyboardMarkup(
    [[KeyboardButton("❌ Cancel Order")]], resize_keyboard=True
)


def get_admin_approve_keyboard(order_id):
    """Approve/Reject keyboard for admin"""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "✅ Approve", callback_data=f"admin_approve_{order_id}"
                )
            ],
            [
                InlineKeyboardButton(
                    "❌ Reject", callback_data=f"admin_reject_{order_id}"
                )
            ],
        ]
    )


def get_support_keyboard():
    """Support keyboard - Send Message button"""
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("💬 Send Message", callback_data="start_support")],
            [
                InlineKeyboardButton(
                    "👉 Direct Contact", url=f"https://t.me/{SUPPORT_USERNAME}"
                )
            ],
        ]
    )


def get_support_cancel_keyboard():
    """Cancel support keyboard"""
    return ReplyKeyboardMarkup(
        [[KeyboardButton("❌ Cancel Support")]], resize_keyboard=True
    )


def get_admin_reply_keyboard(user_id, ticket_id):
    """Admin reply keyboard for support tickets"""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "💬 Reply", callback_data=f"reply_support_{user_id}_{ticket_id}"
                )
            ]
        ]
    )


# ================= ULTRA-FAST FUNCTIONS =================
def get_stock_display():
    """Ultra-fast stock display"""
    stock_text = "🎉 **Shein Coupon Store**\n\n"
    for key, service in SERVICES.items():
        stock_count = len(service["stock"])
        stock_emoji = "🟢" if stock_count > 0 else "🔴"
        stock_text += f"{stock_emoji} {service['name']} Stock: {stock_count}\n"
    return stock_text


def get_stock_display_for_status():
    """Get stock display for bot status messages"""
    stock_text = "📊 **Current Stock:**\n\n"
    for key, service in SERVICES.items():
        stock_count = len(service["stock"])
        stock_emoji = "🟢" if stock_count > 0 else "🔴"
        stock_text += (
            f"{stock_emoji} **{service['name']}** - Stock: **{stock_count}** coupons\n"
        )
    return stock_text


def get_stock_detailed(is_super_admin=False):
    """Detailed stock view"""
    stock_text = "📊 **Coupon Stock Details:**\n\n"
    for key, service in SERVICES.items():
        stock_count = len(service["stock"])
        stock_status = "✅ Available" if stock_count > 0 else "❌ Out of Stock"
        stock_text += f"📦 **{service['name']}**\n"
        stock_text += f"   Price: ₹{service['price']} | Stock: {stock_count} | Status: {stock_status}\n"
        if service["stock"]:
            # Super Admin sees all, others see first 5
            limit = stock_count if is_super_admin else 5
            stock_text += f"   Available: {', '.join([c.replace('@', '') for c in service['stock'][:limit]])}"
            if not is_super_admin and stock_count > 5:
                stock_text += f" 🛒 ... and {stock_count - 5} more"
        stock_text += "\n"
    return stock_text


def get_current_prices():
    """Current prices"""
    price_text = "💰 **Current Coupon Prices:**\n\n"
    for key, service in SERVICES.items():
        price_text += f"📦 **{service['name']}**\n"

        # Get price from pricing tier if available
        current_price = service.get("price", 0)
        if "pricing" in service and service["pricing"]:
            current_price = service["pricing"][0].get("price", current_price)
            price_text += f"   Price: ₹{current_price} / coupon"
            if len(service["pricing"]) > 1 or (
                len(service["pricing"]) == 1 and service["pricing"][0]["min_qty"] != 1
            ):
                price_text += f" (Qty {service['pricing'][0]['min_qty']}-{service['pricing'][0]['max_qty']})"
        else:
            price_text += f"   Price: ₹{current_price} / coupon"

        price_text += f"\n   Stock Available: {len(service['stock'])}\n\n"
    return price_text


def get_redeemable_coupons():
    """Coupons available for redemption"""
    redeem_text = "🎟️ **Available Coupons for Redemption:**\n\n"
    has_coupons = False

    for key, service in SERVICES.items():
        if service["stock"]:
            has_coupons = True
            redeem_text += f"📦 **{service['name']}** (₹{service['price']})\n"
            redeem_text += f"   Stock: {len(service['stock'])} coupons\n"

            if service["stock"]:
                coupons_list = []
                # Remove limit for Super Admin? (Note: is_admin check is usually done before calling this)
                # But here we don't have user_id. Let's keep it limited for redeem menu to avoid spam,
                # but show all in stock report.
                for i, coupon in enumerate(service["stock"][:10], 1):
                    coupons_list.append(f"{i}. {coupon.replace('@', '')}")
                redeem_text += f"   Codes: {', '.join(coupons_list)}\n"

                if len(service["stock"]) > 10:
                    redeem_text += f"   🛒 ... and {len(service['stock']) - 10} more\n"

            redeem_text += "\n"

    if not has_coupons:
        redeem_text = "❌ **No coupons available for redemption!**"

    return redeem_text


def is_admin(user_id):
    """Check if user is admin"""
    return user_id in ADMIN_IDS or user_id == SUPER_ADMIN_ID


def get_menu(user_id):
    """Get appropriate menu"""
    return get_admin_menu(user_id) if is_admin(user_id) else USER_MENU


def get_price_for_quantity(service_key, quantity):
    """Get price for given quantity based on pricing tiers"""
    if service_key not in SERVICES:
        return SERVICES[service_key].get("price", 0)

    service = SERVICES[service_key]

    # Check if pricing tiers exist
    if "pricing" in service and service["pricing"]:
        for tier in service["pricing"]:
            if tier["min_qty"] <= quantity <= tier["max_qty"]:
                return tier["price"]

    # Fallback to default price
    return service.get("price", 0)


def get_pricing_display(service_key):
    """Get pricing tiers display text"""
    if service_key not in SERVICES:
        return "Price: N/A"

    service = SERVICES[service_key]

    # Check if pricing tiers exist
    if "pricing" in service and service["pricing"]:
        pricing_text = "**Pricing:**\n"
        for tier in service["pricing"]:
            if tier["min_qty"] == tier["max_qty"]:
                pricing_text += f" • Qty {tier['min_qty']}: ₹{tier['price']} / coupon\n"
            else:
                pricing_text += f" • Qty {tier['min_qty']}-{tier['max_qty']}: ₹{tier['price']} / coupon\n"
        return pricing_text

    # Fallback to default price
    return f"**Price:** ₹{service.get('price', 0)} / coupon"


def get_services_keyboard():
    """Services keyboard"""
    keyboard = []
    for key, service in SERVICES.items():
        # Show base price or first tier price
        base_price = service.get("price", 0)
        if "pricing" in service and service["pricing"]:
            base_price = service["pricing"][0]["price"]
        button_text = f"✅ {service['name']} | ₹{base_price}"
        keyboard.append(
            [InlineKeyboardButton(button_text, callback_data=f"select_{key}")]
        )

    keyboard.append(
        [InlineKeyboardButton("❌ Cancel", callback_data="cancel_selection")]
    )
    return InlineKeyboardMarkup(keyboard)


def get_add_coupon_keyboard():
    """Add coupon keyboard - dynamically shows all categories"""
    keyboard = []
    for key, service in SERVICES.items():
        button_text = f"{service['name']}"
        keyboard.append([InlineKeyboardButton(button_text, callback_data=f"add_{key}")])
    keyboard.append([InlineKeyboardButton("🔙 Cancel", callback_data="cancel_add")])
    return InlineKeyboardMarkup(keyboard)


def get_change_price_keyboard():
    """Change price keyboard - dynamically shows all categories"""
    keyboard = []
    for key, service in SERVICES.items():
        button_text = f"{service['name']}"
        keyboard.append(
            [InlineKeyboardButton(button_text, callback_data=f"price_{key}")]
        )
    keyboard.append([InlineKeyboardButton("🔙 Cancel", callback_data="cancel_price")])
    return InlineKeyboardMarkup(keyboard)


def get_redeem_keyboard():
    """Redeem keyboard"""
    keyboard = []
    for key, service in SERVICES.items():
        stock_count = len(service["stock"])
        if stock_count > 0:
            button_text = f"🎟️ {service['name']} (Stock: {stock_count})"
            keyboard.append(
                [InlineKeyboardButton(button_text, callback_data=f"redeem_{key}")]
            )

    if not keyboard:
        return None

    keyboard.append([InlineKeyboardButton("🔙 Cancel", callback_data="cancel_redeem")])
    return InlineKeyboardMarkup(keyboard)


def generate_upi_qr(amount, order_id):
    """Generate UPI QR code for exact amount"""
    upi_link = (
        f"upi://pay?pa={UPI_ID}&pn=SheinCoupon&am={amount}&tn=Order_{order_id}&cu=INR"
    )

    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_L,
        box_size=10,
        border=4,
    )
    qr.add_data(upi_link)
    qr.make(fit=True)

    img = qr.make_image(fill_color="black", back_color="white")

    # Convert to bytes
    img_bytes = io.BytesIO()
    img.save(img_bytes, format="PNG")
    img_bytes.seek(0)

    return img_bytes


# ================= ULTRA-FAST COMMAND HANDLERS =================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ultra-fast start command"""
    global bot_status
    user_id = update.effective_user.id
    all_users.add(user_id)

    # Check for deep-link parameters (e.g., /start approve_ORD000001)
    if context.args:
        arg = context.args[0]
        if arg.startswith("approve_") or arg.startswith("reject_"):
            if not is_admin(user_id):
                await update.message.reply_text("❌ Admin only action!")
                return

            # Create a mock update to pass to handle_callback_query
            # Since handle_callback_query expects an update with callback_query
            # we need to decide how to handle this.
            # Easiest way is to just call a function that processes these strings.
            # But handle_callback_query already has the logic.
            # Let's refactor slightly or just simulate it.

            # For simplicity, we can redirect to a new function or just handle it here.
            # Given the "ULTRA-FAST" requirement, let's keep it simple.

            if arg.startswith("approve_"):
                order_id = arg[len("approve_") :]
                data = f"admin_approve_{order_id}"
            else:
                order_id = arg[len("reject_") :]
                data = f"admin_reject_{order_id}"

            # We need to simulate a callback query because handle_callback_query uses query.answer(), query.from_user.id, etc.
            # It's cleaner to handle it directly or via a shared logic function.
            # Let's create a minimal mock query object.

            class MockQuery:
                def __init__(self, u, d, b):
                    self.from_user = u
                    self.data = d
                    self.bot = b
                    self.message = update.message

                async def answer(self, text=None, show_alert=False):
                    pass

                async def edit_message_text(
                    self, text, parse_mode=None, reply_markup=None
                ):
                    await self.message.reply_text(
                        text, parse_mode=parse_mode, reply_markup=reply_markup
                    )

                async def edit_message_caption(self, caption, parse_mode=None):
                    await self.message.reply_text(caption, parse_mode=parse_mode)

            mock_query = MockQuery(update.effective_user, data, context.bot)

            # Create a dummy update object for callback query handler
            class MockUpdate:
                def __init__(self, q):
                    self.callback_query = q

            await handle_callback_query(MockUpdate(mock_query), context)
            return

    # Clear user state if exists
    if user_id in user_state:
        internal_order_id = user_state[user_id].get("internal_order_id")
        if internal_order_id and internal_order_id in orders:
            if orders[internal_order_id]["status"] == "pending":
                orders[internal_order_id]["status"] = "cancelled"
        del user_state[user_id]

    # Check if bot is OFF (admins can still use /start)
    if bot_status == "OFF" and not is_admin(user_id):
        stock_display = get_stock_display_for_status()
        await update.message.reply_text(
            f"⏸️ **Bot is currently OFF!**\n\n"
            f"Bot abhi temporarily band hai.\n"
            f"Kripya thodi der baad try karein.\n\n"
            f"{stock_display}\n\n"
            f"Thank you for your patience! 🙏",
            parse_mode="Markdown",
        )
        save_data()
        return

    welcome_text = f"""
{get_stock_display()}

Hello, **{update.effective_user.first_name}!** 👋

If you want to buy coupons, select from the buttons below:
    """

    await update.message.reply_text(
        welcome_text, reply_markup=get_menu(user_id), parse_mode="Markdown"
    )
    save_data()


async def handle_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ultra-fast message handler"""
    global orders, all_users, order_counter, redeemed_coupons, payment_proofs, bot_status, UPI_ID

    user_id = update.effective_user.id
    text = update.message.text

    # Check if user is blocked (except for admin and /start command)
    if user_id in blocked_users and not is_admin(user_id):
        if text and ("/start" in text or text == "start"):
            await update.message.reply_text(
                "❌ **You are blocked!**\n\n"
                "Aap ko bot use karne ki permission nahi hai.\n"
                "Contact admin for more information.",
                parse_mode="Markdown",
            )
            return
        # Ignore all other messages from blocked users
        return

    # Check if bot is OFF (except for admin and /start command)
    if bot_status == "OFF" and not is_admin(user_id):
        if text and ("/start" in text or text == "start"):
            await update.message.reply_text(
                "⏸️ **Bot is currently OFF!**\n\n"
                "Bot abhi temporarily band hai.\n"
                "Kripya thodi der baad try karein.\n\n"
                "Thank you for your patience! 🙏",
                parse_mode="Markdown",
            )
            return
        # Ignore all other messages when bot is OFF
        return

    # Clear state if user types /start
    if text and ("/start" in text or text == "start"):
        if user_id in user_state:
            internal_order_id = user_state[user_id].get("internal_order_id")
            if internal_order_id and internal_order_id in orders:
                if orders[internal_order_id]["status"] == "pending":
                    orders[internal_order_id]["status"] = "cancelled"
            del user_state[user_id]

    all_users.add(user_id)

    # Check if user is sending payment proof
    if (
        user_id in user_state
        and user_state[user_id].get("action") == "waiting_payment_proof"
    ):
        order_id = user_state[user_id].get("order_id")

        # Check if order already has proof or is already processed
        if order_id in orders:
            if orders[order_id]["status"] in ["approved", "rejected"]:
                await update.message.reply_text(
                    "⚠️ **This order has already been processed!**\n\n"
                    "Please check your order history.",
                    reply_markup=get_menu(user_id),
                )
                if user_id in user_state:
                    del user_state[user_id]
                return

            if order_id in payment_proofs:
                await update.message.reply_text(
                    "⚠️ **Payment proof already received!**\n\n"
                    "Please wait for admin verification.",
                    reply_markup=get_menu(user_id),
                )
                return

        if update.message.photo:  # User sent screenshot
            # Store proof
            payment_proofs[order_id] = {
                "type": "screenshot",
                "user_id": user_id,
                "username": update.effective_user.username,
                "first_name": update.effective_user.first_name,
                "timestamp": datetime.now().isoformat(),
            }

            # Notify user
            await update.message.reply_text(
                "✅ **Screenshot received!**\n\n"
                "Verification ke liye gaya hai, 5–10 min wait karein.",
                reply_markup=get_menu(user_id),
            )

            # Notify all admins
            for admin_id in ADMIN_IDS:
                try:
                    await context.bot.send_photo(
                        chat_id=admin_id,
                        photo=update.message.photo[-1].file_id,
                        caption=f"🆕 **Payment Proof Received!**\n\n"
                        f"📋 **Order ID:** {order_id}\n"
                        f"👤 **User:** {update.effective_user.first_name}\n"
                        f"📦 **Service:** {orders[order_id].get('service_name', 'Unknown')}\n"
                        f"🔢 **Quantity:** {orders[order_id].get('quantity', 1)}\n"
                        f"💰 **Amount:** ₹{orders[order_id].get('amount', 0)}\n"
                        f"📸 **Type:** Screenshot\n"
                        f"🕒 **Time:** {datetime.now().strftime('%I:%M %p')}",
                        reply_markup=get_admin_approve_keyboard(order_id),
                    )
                except:
                    pass

            del user_state[user_id]
            save_data()
            return

        elif text and text.strip():  # User sent UTR
            payment_proofs[order_id] = {
                "type": "utr",
                "utr": text.strip(),
                "user_id": user_id,
                "username": update.effective_user.username,
                "first_name": update.effective_user.first_name,
                "timestamp": datetime.now().isoformat(),
            }

            # Notify user
            await update.message.reply_text(
                "✅ **UTR received!**\n\n"
                "Verification ke liye gaya hai, 5–10 min wait karein.",
                reply_markup=get_menu(user_id),
            )

            # Notify all admins
            for admin_id in ADMIN_IDS:
                try:
                    await context.bot.send_message(
                        chat_id=admin_id,
                        text=f"🆕 **Payment Proof Received!**\n\n"
                        f"📋 **Order ID:** {order_id}\n"
                        f"👤 **User:** {update.effective_user.first_name}\n"
                        f"📦 **Service:** {orders[order_id].get('service_name', 'Unknown')}\n"
                        f"🔢 **Quantity:** {orders[order_id].get('quantity', 1)}\n"
                        f"💰 **Amount:** ₹{orders[order_id].get('amount', 0)}\n"
                        f"📝 **Type:** UTR\n"
                        f"🔢 **UTR:** `{text.strip()}`\n"
                        f"🕒 **Time:** {datetime.now().strftime('%I:%M %p')}",
                        parse_mode="Markdown",
                        reply_markup=get_admin_approve_keyboard(order_id),
                    )
                except:
                    pass

            del user_state[user_id]
            save_data()
            return

    # Cancel Order
    if text == "❌ Cancel Order":
        if user_id in user_state:
            state = user_state[user_id]
            service_name = state.get("service_name", "Unknown")

            current_order_id = state.get("internal_order_id")
            if current_order_id and current_order_id in orders:
                orders[current_order_id]["status"] = "cancelled"

            await update.message.reply_text(
                f"❌ **Order Cancelled Successfully!**\n\n"
                f"📦 **Service:** {service_name}\n"
                f"✅ **Process stopped.**",
                reply_markup=get_menu(user_id),
                parse_mode="Markdown",
            )
            save_data()
            return
        else:
            await update.message.reply_text(
                "⚠️ No active order to cancel.", reply_markup=get_menu(user_id)
            )
            return

    # ADMIN MENU
    if is_admin(user_id):
        if text == "📦 Add Coupons":
            await update.message.reply_text(
                "📦 **Select service to add coupons:**",
                reply_markup=get_add_coupon_keyboard(),
            )
            return
        elif text == "📊 View Stock":
            if user_id == SUPER_ADMIN_ID:
                await update.message.reply_text(
                    "⏳ **Fetching stock from all bots...**"
                )

                try:
                    load_bots_config()
                    stock_report = "📊 **ALL BOTS STOCK REPORT**\n\n"

                    # Current bot (live memory)
                    current_bot_name = SHOP_NAME
                    stock_report += f"🤖 **{current_bot_name} (Current)**\n"
                    for key, service in SERVICES.items():
                        count = len(service["stock"])
                        icon = "🟢" if count > 0 else "🔴"
                        stock_report += f"   {icon} {service['name']}: {count}\n"
                    stock_report += "\n"

                    # Other bots
                    for bot_id, bot_config in BOTS_CONFIG.items():
                        if bot_config.get("token") == BOT_TOKEN:
                            continue  # Already added

                        bot_name = bot_config.get("shop_name", bot_id)
                        data_file = bot_config.get("data_file")

                        stock_report += f"🤖 **{bot_name}**\n"

                        if data_file and os.path.exists(data_file):
                            try:
                                b_data = load_bot_data_from_file(data_file)
                                if b_data and "services" in b_data:
                                    services = b_data["services"]
                                    if not services:
                                        stock_report += "   (No services)\n"
                                    for s_key, s_val in services.items():
                                        s_count = len(s_val.get("stock", []))
                                        s_icon = "🟢" if s_count > 0 else "🔴"
                                        stock_report += f"   {s_icon} {s_val.get('name', s_key)}: {s_count}\n"
                                else:
                                    stock_report += "   (No data)\n"
                            except:
                                stock_report += "   (Error reading data)\n"
                        else:
                            stock_report += "   (Data file not found)\n"

                        stock_report += "\n"

                    await update.message.reply_text(
                        stock_report,
                        reply_markup=get_admin_menu(user_id),
                        parse_mode="Markdown",
                    )
                except Exception as e:
                    await update.message.reply_text(
                        f"❌ Error fetching all stocks: {e}",
                        reply_markup=get_admin_menu(user_id),
                    )
            else:
                await update.message.reply_text(
                    get_stock_detailed(is_super_admin=(user_id == SUPER_ADMIN_ID)),
                    reply_markup=get_admin_menu(user_id),
                    parse_mode="Markdown",
                )
            return
        elif text == "🔄 Redeem Coupon":
            redeem_text = get_redeemable_coupons()

            if "No coupons" in redeem_text:
                await update.message.reply_text(
                    redeem_text,
                    reply_markup=get_admin_menu(user_id),
                    parse_mode="Markdown",
                )
            else:
                redeem_text += "\n\n**How many coupons do you want to redeem?**\n"
                redeem_text += "Enter quantity:"

                await update.message.reply_text(
                    redeem_text,
                    reply_markup=ReplyKeyboardMarkup(
                        [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                    ),
                    parse_mode="Markdown",
                )
                user_state[user_id] = {"action": "redeem_quantity"}
            return
        elif text == "💰 Change Prices":
            await update.message.reply_text(
                get_current_prices() + "\n👇 **Select service to change price:**",
                reply_markup=get_change_price_keyboard(),
                parse_mode="Markdown",
            )
            return
        elif text == "📢 Broadcast":
            await update.message.reply_text(
                "📢 **Ultra-Fast Broadcast**\n\n"
                "Send the message you want to broadcast:",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
                parse_mode="Markdown",
            )
            user_state[user_id] = {"action": "broadcast"}
            return
        elif text == "🔍 View Proofs":
            proofs_text = "📋 **Pending Payment Proofs:**\n\n"
            pending_count = 0

            for order_id, proof in payment_proofs.items():
                if order_id in orders and orders[order_id]["status"] == "pending_proof":
                    pending_count += 1
                    order = orders[order_id]
                    proofs_text += f"🆔 **Order ID:** {order_id}\n"
                    proofs_text += (
                        f"👤 **User:** {proof.get('first_name', 'Unknown')}\n"
                    )
                    proofs_text += (
                        f"📦 **Service:** {order.get('service_name', 'Unknown')}\n"
                    )
                    proofs_text += f"🔢 **Quantity:** {order.get('quantity', 1)}\n"
                    proofs_text += f"💰 **Amount:** ₹{order.get('amount', 0)}\n"
                    proofs_text += (
                        f"📸 **Proof Type:** {proof.get('type', 'Unknown')}\n"
                    )

                    if proof.get("type") == "utr":
                        proofs_text += f"🔢 **UTR:** `{proof.get('utr', 'N/A')}`\n"

                    proofs_text += f"🕒 **Received:** {proof.get('timestamp', 'N/A')}\n"
                    proofs_text += f"─────────────────\n"

            if pending_count == 0:
                proofs_text = "✅ **No pending payment proofs!**"

            await update.message.reply_text(
                proofs_text, parse_mode="Markdown", reply_markup=get_admin_menu(user_id)
            )
            return
        elif text == "💬 Reply to Ticket":
            await update.message.reply_text(
                "💬 **Reply to Support Ticket**\n\n"
                "Aap ticket number se reply kar sakte hain.\n\n"
                "**Usage:**\n"
                "• `/reply_ticket TKT-12345678` - Ticket number ke saath\n"
                "• Ya ticket number type karein (e.g., `TKT-12345678`)\n\n"
                "👇 **Ticket number bhejein:**",
                parse_mode="Markdown",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            user_state[user_id] = {"action": "entering_ticket_number"}
            return
        elif text == "🚫 Block User":
            await update.message.reply_text(
                "🚫 **Block User**\n\n"
                "User ko block karne ke liye uska Telegram Chat ID bhejein.\n\n"
                "**Usage:**\n"
                "• `/block_user 123456789` - Chat ID ke saath\n"
                "• Ya chat ID type karein (e.g., `123456789`)\n\n"
                "👇 **Chat ID bhejein:**",
                parse_mode="Markdown",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            user_state[user_id] = {"action": "blocking_user"}
            return
        elif text == "✅ Unblock User":
            await update.message.reply_text(
                "✅ **Unblock User**\n\n"
                "User ko unblock karne ke liye uska Telegram Chat ID bhejein.\n\n"
                "**Usage:**\n"
                "• `/unblock_user 123456789` - Chat ID ke saath\n"
                "• Ya chat ID type karein (e.g., `123456789`)\n\n"
                "👇 **Chat ID bhejein:**",
                parse_mode="Markdown",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            user_state[user_id] = {"action": "unblocking_user"}
            return
        elif text == "✏️ Change UPI":
            await update.message.reply_text(
                f"💰 **Current UPI ID:** `{UPI_ID}`\n\n"
                f"👇 **New UPI ID bhejein:**\n\n"
                f"Example: `user@upi`, `newid@okicici`",
                parse_mode="Markdown",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            user_state[user_id] = {"action": "changing_upi"}
            return
        elif text == "➕ Add New Category":
            await update.message.reply_text(
                "➕ **Add New Category**\n\n"
                "Nayi category banane ke liye:\n"
                "1️⃣ Category ka naam bhejein (e.g., `Bigbasket`, `Amazon`, etc.)\n"
                "2️⃣ Price set karein\n"
                "3️⃣ Codes add karein\n\n"
                "👇 **Category ka naam bhejein:**",
                parse_mode="Markdown",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            user_state[user_id] = {"action": "creating_category_name"}
            return
        elif text == "🗑️ Delete Category":
            if not is_admin(user_id):
                return

            # Show all categories for deletion
            if not SERVICES:
                await update.message.reply_text(
                    "❌ **No categories found!**\n\n" "Koi category exist nahi karti.",
                    reply_markup=get_admin_menu(user_id),
                )
                return

            # Create keyboard with all categories
            keyboard = []
            for key, service in SERVICES.items():
                button_text = f"🗑️ {service['name']}"
                keyboard.append(
                    [
                        InlineKeyboardButton(
                            button_text, callback_data=f"delete_cat_{key}"
                        )
                    ]
                )
            keyboard.append(
                [InlineKeyboardButton("🔙 Cancel", callback_data="cancel_delete_cat")]
            )

            await update.message.reply_text(
                "🗑️ **Delete Category**\n\n"
                "Konsi category delete karni hai select karein:\n\n"
                "⚠️ **Warning:** Yeh action permanent hai! Category aur uska saara stock delete ho jayega.",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode="Markdown",
            )
            return

        elif text == "📜 Sold Coupons":
            await sold_coupons_command(update, context)
            return

        elif text == "📥 Export Coupons":
            if user_id == SUPER_ADMIN_ID:
                await export_coupons_command(update, context)
            return

        elif text == "📥 Restore Data":
            if user_id == SUPER_ADMIN_ID:
                await update.message.reply_text(
                    "⚠️ **Restore Mode**\n\n"
                    "Please upload your **Backup ZIP file** now to restore data.\n"
                    "Caption it `/restore` if needed.",
                    parse_mode="Markdown",
                )
            return

        elif text == "🔴 Bot OFF" or text == "🟢 Bot ON":
            # Toggle bot status
            old_status = bot_status

            if bot_status == "ON":
                bot_status = "OFF"
                status_emoji = "🔴"
                status_text = "OFF"
                action_text = "band kar diya"
            else:
                bot_status = "ON"
                status_emoji = "🟢"
                status_text = "ON"
                action_text = "on kar diya"

            save_data()

            # Notify admin
            await update.message.reply_text(
                f"{status_emoji} **Bot {status_text} ho gaya!**\n\n"
                f"Bot ab {action_text} gaya hai.\n\n"
                f"Status: **{bot_status}**",
                parse_mode="Markdown",
                reply_markup=get_admin_menu(user_id),
            )

            # Broadcast to all users with stock info
            stock_display = get_stock_display_for_status()

            if bot_status == "ON":
                broadcast_msg = (
                    f"🟢 **Bot ON ho gaya!**\n\n"
                    f"Bot ab available hai, aap orders place kar sakte hain!\n\n"
                    f"{stock_display}\n\n"
                    f"Thank you for your patience! 🙏"
                )
            else:
                broadcast_msg = (
                    f"🔴 **Bot OFF ho gaya!**\n\n"
                    f"Bot ab temporarily band hai.\n\n"
                    f"{stock_display}\n\n"
                    f"Jaldi hi wapas available hoga. Kripya thodi der baad try karein.\n\n"
                    f"Thank you for your patience! 🙏"
                )

            # Broadcast to all users
            total_users = len(all_users)
            user_list = list(all_users)
            chunk_size = 200
            chunks = [
                user_list[i : i + chunk_size] for i in range(0, total_users, chunk_size)
            ]

            total_sent = 0
            total_failed = 0

            for chunk in chunks:
                tasks = []
                for uid in chunk:
                    # Skip admins from broadcast
                    if not is_admin(uid):
                        tasks.append(
                            ultra_broadcast_send(context.bot, uid, broadcast_msg)
                        )

                results = await asyncio.gather(*tasks, return_exceptions=True)

                for result in results:
                    if result:
                        total_sent += 1
                    else:
                        total_failed += 1

            # Notify admin about broadcast
            await update.message.reply_text(
                f"📢 **Broadcast Complete!**\n\n"
                f"✅ Sent: {total_sent}\n"
                f"❌ Failed: {total_failed}\n"
                f"📊 Total Users: {total_users}",
                parse_mode="Markdown",
                reply_markup=get_admin_menu(user_id),
            )
            return

        elif text == "📋 Stock Report":
            if user_id != SUPER_ADMIN_ID:
                return

            await update.message.reply_text("🔄 Generating stock report...")
            try:
                # Load all bots config
                load_bots_config()

                # Aggregate data from all bots
                all_sold_by_service = {}  # {bot_name: {service: [codes]}}
                all_stock_by_service = {}  # {bot_name: {service: [codes]}}
                all_services = set()

                # Process current bot data
                current_bot_name = SHOP_NAME
                sold_by_service = {}
                for order_id, order in orders.items():
                    if order.get("status") == "approved" and order.get("coupon_codes"):
                        service_name = order.get("service_name", "Unknown")
                        if service_name not in sold_by_service:
                            sold_by_service[service_name] = []
                        sold_by_service[service_name].extend(order["coupon_codes"])
                        all_services.add(service_name)

                stock_by_service = {}
                for key, service in SERVICES.items():
                    service_name = service["name"]
                    stock_by_service[service_name] = service["stock"]
                    all_services.add(service_name)

                all_sold_by_service[current_bot_name] = sold_by_service
                all_stock_by_service[current_bot_name] = stock_by_service

                # Process other bots' data
                for bot_id, bot_config in BOTS_CONFIG.items():
                    if bot_config.get("token") == BOT_TOKEN:
                        continue  # Skip current bot

                    bot_data_file = bot_config.get("data_file")
                    if not bot_data_file:
                        continue

                    bot_data = load_bot_data_from_file(bot_data_file)
                    if not bot_data:
                        continue

                    bot_name = bot_config.get("shop_name", bot_id)
                    bot_orders = bot_data.get("orders", {})
                    bot_services = bot_data.get("services", {})

                    bot_sold_by_service = {}
                    for order_id, order in bot_orders.items():
                        if order.get("status") == "approved" and order.get(
                            "coupon_codes"
                        ):
                            service_name = order.get("service_name", "Unknown")
                            if service_name not in bot_sold_by_service:
                                bot_sold_by_service[service_name] = []
                            bot_sold_by_service[service_name].extend(
                                order["coupon_codes"]
                            )
                            all_services.add(service_name)

                    bot_stock_by_service = {}
                    for key, service in bot_services.items():
                        service_name = service.get("name", key)
                        bot_stock_by_service[service_name] = service.get("stock", [])
                        all_services.add(service_name)

                    all_sold_by_service[bot_name] = bot_sold_by_service
                    all_stock_by_service[bot_name] = bot_stock_by_service

                # Build report message
                report_lines = []
                report_lines.append("📋 **ALL BOTS STOCK REPORT**\n")

                # Sort services: numeric first (descending), then alphabetical
                def sort_key(service_name):
                    import re

                    match = re.match(r"(\d+)", service_name)
                    if match:
                        return (-int(match.group(1)), service_name.lower())
                    return (1, service_name.lower())

                sorted_services = sorted(all_services, key=sort_key)

                # Show stock per bot
                for bot_name in sorted(all_stock_by_service.keys()):
                    bot_stock = all_stock_by_service[bot_name]
                    report_lines.append(f"\n🤖 **Bot: {bot_name}**")
                    report_lines.append("")

                    for service_name in sorted_services:
                        codes = bot_stock.get(service_name, [])
                        report_lines.append(
                            f"**{service_name}** ({len(codes)} available)"
                        )

                        if codes:
                            # Remove limit for Super Admin
                            limit = len(codes) if user_id == SUPER_ADMIN_ID else 20
                            for coupon in codes[:limit]:
                                report_lines.append(f"  {coupon.replace('@', '')}")
                            if user_id != SUPER_ADMIN_ID and len(codes) > 20:
                                report_lines.append(
                                    f"  🛒 ... and {len(codes) - 20} more"
                                )
                        else:
                            report_lines.append("  (Out of Stock)")
                        report_lines.append("")

                # Add sold coupons section (aggregated)
                report_lines.append("**Sell huye (All Bots Combined):**")
                report_lines.append("")

                total_sold = 0
                for service_name in sorted_services:
                    service_sold = []
                    for bot_name in all_sold_by_service:
                        service_sold.extend(
                            all_sold_by_service[bot_name].get(service_name, [])
                        )

                    if service_sold:
                        report_lines.append(
                            f"**{service_name}:** ({len(service_sold)} total)"
                        )
                        # Remove limit for Super Admin
                        limit = len(service_sold) if user_id == SUPER_ADMIN_ID else 20
                        for code in service_sold[:limit]:
                            report_lines.append(f"  {code.replace('@', '')}")
                        if user_id != SUPER_ADMIN_ID and len(service_sold) > 20:
                            report_lines.append(
                                f"  🛒 ... and {len(service_sold) - 20} more"
                            )
                        report_lines.append("")
                        total_sold += len(service_sold)

                if total_sold == 0:
                    report_lines.append("  (No coupons sold yet)")

                report_text = "\n".join(report_lines)

                # Send in chat (split if too long)
                # Send in chat (using helper)
                await send_long_message(context, user_id, report_text)

                # Ask if user wants txt file
                await update.message.reply_text(
                    "💾 **Save as TXT file?**\n\n"
                    "Type `/save_report` to generate and download TXT file.",
                    parse_mode="Markdown",
                    reply_markup=get_admin_menu(user_id),
                )

            except Exception as e:
                await update.message.reply_text(
                    f"❌ **Error generating report:** {e}",
                    reply_markup=get_admin_menu(user_id),
                )
            return

        elif text == "📊 Sales Report":
            if user_id != SUPER_ADMIN_ID:
                return

            msg = await update.message.reply_text("🔄 Generating report...")
            try:
                # Load all bots config
                load_bots_config()

                # Aggregate data from all bots
                all_sold_data = {}  # {bot_name: {service: [items]}}
                all_stock_data = {}  # {bot_name: {service: stock}}
                all_services = set()  # All unique services across all bots

                # Process current bot data
                current_bot_name = SHOP_NAME
                sold_data = {}
                for order_id, order in orders.items():
                    if order.get("status") == "approved" and order.get("coupon_codes"):
                        service = order.get("service_name", "Unknown")
                        if service not in sold_data:
                            sold_data[service] = []
                        all_services.add(service)
                        for code in order["coupon_codes"]:
                            sold_data[service].append(
                                {
                                    "code": code,
                                    "date": order.get("date", "N/A"),
                                    "user": order.get("first_name", "Unknown"),
                                    "order_id": order_id,
                                }
                            )

                stock_data = {}
                for key, service in SERVICES.items():
                    stock_data[service["name"]] = service["stock"]
                    all_services.add(service["name"])

                all_sold_data[current_bot_name] = sold_data
                all_stock_data[current_bot_name] = stock_data

                # Process other bots' data
                for bot_id, bot_config in BOTS_CONFIG.items():
                    if bot_config.get("token") == BOT_TOKEN:
                        continue  # Skip current bot (already processed)

                    bot_data_file = bot_config.get("data_file")
                    if not bot_data_file:
                        continue

                    bot_data = load_bot_data_from_file(bot_data_file)
                    if not bot_data:
                        continue

                    bot_name = bot_config.get("shop_name", bot_id)
                    bot_orders = bot_data.get("orders", {})
                    bot_services = bot_data.get("services", {})

                    bot_sold_data = {}
                    for order_id, order in bot_orders.items():
                        if order.get("status") == "approved" and order.get(
                            "coupon_codes"
                        ):
                            service = order.get("service_name", "Unknown")
                            if service not in bot_sold_data:
                                bot_sold_data[service] = []
                            all_services.add(service)
                            for code in order["coupon_codes"]:
                                bot_sold_data[service].append(
                                    {
                                        "code": code,
                                        "date": order.get("date", "N/A"),
                                        "user": order.get("first_name", "Unknown"),
                                        "order_id": order_id,
                                        "bot": bot_name,
                                    }
                                )

                    bot_stock_data = {}
                    for key, service in bot_services.items():
                        bot_stock_data[service.get("name", key)] = service.get(
                            "stock", []
                        )
                        all_services.add(service.get("name", key))

                    all_sold_data[bot_name] = bot_sold_data
                    all_stock_data[bot_name] = bot_stock_data

                # Generate Report Text
                timestamp = datetime.now().strftime("%d-%b-%Y %I:%M %p")
                report_content = f"📊 ALL BOTS SALES REPORT\n"
                report_content += f"📅 Generated on: {timestamp}\n"
                report_content += "=" * 50 + "\n\n"

                # Sort services: numeric keys first (descending), then alphabetical
                def sort_key_for_report(service_name):
                    # Extract numeric part if exists
                    import re

                    match = re.match(r"(\d+)", service_name)
                    if match:
                        return (-int(match.group(1)), service_name.lower())
                    return (1, service_name.lower())

                sorted_services = sorted(all_services, key=sort_key_for_report)

                # SUMMARY SECTION - Aggregate across all bots
                report_content += "📈 SUMMARY STATS (All Bots Combined):\n"
                report_content += "-" * 30 + "\n"
                for service_name in sorted_services:
                    total_sold = 0
                    total_stock = 0
                    for bot_name in all_sold_data:
                        total_sold += len(all_sold_data[bot_name].get(service_name, []))
                    for bot_name in all_stock_data:
                        total_stock += len(
                            all_stock_data[bot_name].get(service_name, [])
                        )
                    report_content += f"• {service_name}: Sold {total_sold} | Remaining {total_stock}\n"
                report_content += "\n" + "=" * 50 + "\n\n"

                # SOLD COUPONS DETAILS - Per Bot
                report_content += "✅ SOLD COUPONS (Bot-wise):\n"
                report_content += "-" * 40 + "\n"
                if not any(all_sold_data.values()):
                    report_content += "No sales yet.\n"
                else:
                    for bot_name in sorted(all_sold_data.keys()):
                        bot_sold = all_sold_data[bot_name]
                        if not bot_sold:
                            continue
                        report_content += f"\n🤖 **Bot: {bot_name}**\n"
                        for service_name in sorted_services:
                            items = bot_sold.get(service_name, [])
                            if items:
                                report_content += (
                                    f"  📦 {service_name} ({len(items)} sold):\n"
                                )
                                # Remove limit for Super Admin file report (though it's already Super Admin only)
                                # Let's show all
                                for item in items:
                                    report_content += f"     - {item['code'].replace('@', '')} | {item['user']} | {item['date']}\n"
                report_content += "\n" + "=" * 50 + "\n\n"

                # REMAINING STOCK DETAILS - Per Bot
                report_content += "📦 REMAINING STOCK (Bot-wise):\n"
                report_content += "-" * 40 + "\n"
                for bot_name in sorted(all_stock_data.keys()):
                    bot_stock = all_stock_data[bot_name]
                    if not bot_stock:
                        continue
                    report_content += f"\n🤖 **Bot: {bot_name}**\n"
                    for service_name in sorted_services:
                        codes = bot_stock.get(service_name, [])
                        if codes:
                            report_content += (
                                f"  📦 {service_name} ({len(codes)} available):\n"
                            )
                            for code in codes[:10]:  # Limit to 10 per service
                                report_content += f"     - {code}\n"
                            if len(codes) > 10:
                                report_content += (
                                    f"     🛒 ... and {len(codes) - 10} more\n"
                                )

                # Save to file
                filename = (
                    f"Sales_Report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
                )
                with open(filename, "w", encoding="utf-8") as f:
                    f.write(report_content)

                # Send file
                await context.bot.send_document(
                    chat_id=user_id,
                    document=open(filename, "rb"),
                    caption=f"📊 **All Bots Sales Report**\n📅 {timestamp}",
                    parse_mode="Markdown",
                )

                # Cleanup
                os.remove(filename)
                await msg.delete()

            except Exception as e:
                await msg.edit_text(f"❌ Error compiling report: {e}")
            return

        elif text == "➕ Create New Bot":
            if user_id != SUPER_ADMIN_ID:
                return

            await update.message.reply_text(
                "➕ **Create New Bot**\n\n"
                "Naya bot banane ke liye yeh information chahiye:\n\n"
                "1️⃣ **Bot Token** (Telegram @BotFather se)\n"
                "2️⃣ **Shop Name** (e.g., 'My Shop')\n"
                "3️⃣ **Support Username** (e.g., '@support')\n"
                "4️⃣ **Admin ID** (Telegram Chat ID)\n"
                "5️⃣ **UPI ID** (e.g., 'user@upi')\n\n"
                "👇 **Format mein bhejein:**\n\n"
                "`token|shop_name|support_username|admin_id|upi_id`\n\n"
                "**Example:**\n"
                "`123456:ABC-DEF|My Shop|@support|123456789|user@upi`\n\n"
                "Ya step by step bhej sakte hain. Pehle 'token' type karein:",
                parse_mode="Markdown",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            user_state[user_id] = {"action": "creating_bot_token"}
            return

        elif text == "🤖 Manage Bots":
            if user_id != SUPER_ADMIN_ID:
                return

            load_bots_config()

            if not BOTS_CONFIG:
                await update.message.reply_text(
                    "❌ **No bots found!**\n\n" "Pehle koi bot create karein.",
                    reply_markup=get_admin_menu(user_id),
                )
                return

            # Build bots list
            bots_text = "🤖 **All Bots:**\n\n"
            for bot_id, bot_config in BOTS_CONFIG.items():
                status_emoji = "🟢" if bot_config.get("status", "ON") == "ON" else "🔴"
                bots_text += (
                    f"{status_emoji} **{bot_config.get('shop_name', bot_id)}**\n"
                )
                bots_text += f"   🆔 ID: `{bot_id}`\n"
                bots_text += f"   📊 Status: {bot_config.get('status', 'ON')}\n"
                bots_text += f"   👤 Admin: {bot_config.get('admin_ids', [])}\n"
                bots_text += (
                    f"   📅 Created: {bot_config.get('created_at', 'N/A')[:10]}\n\n"
                )

            bots_text += "\n**Commands:**\n"
            bots_text += "• `/bot_off <bot_id>` - Bot ko OFF karein\n"
            bots_text += "• `/bot_on <bot_id>` - Bot ko ON karein\n"
            bots_text += "• `/bot_delete <bot_id>` - Bot delete karein\n\n"
            bots_text += "**Example:** `/bot_off bot_123`"

            await update.message.reply_text(
                bots_text, parse_mode="Markdown", reply_markup=get_admin_menu(user_id)
            )
            return

    # USER MENU
    if text == "🛒 Buy Coupon":
        services_text = "**🛒 Select Service:**\n\n"
        services_text += get_stock_display()
        services_text += "\n👇 **Click on service below**"

        await update.message.reply_text(
            services_text, reply_markup=get_services_keyboard(), parse_mode="Markdown"
        )
        return

    elif text == "📜 History":
        user_orders = []
        for order_id, order in orders.items():
            if order["user"] == user_id:
                user_orders.append((order_id, order))

        if not user_orders:
            history_text = (
                "📭 **No orders found!**\n\nYou haven't placed any order yet."
            )
        else:
            history_text = "📜 **Your Order History:**\n\n"
            for order_id, order in user_orders[:15]:
                status_emoji = (
                    "✅"
                    if order["status"] == "approved"
                    else (
                        "❌"
                        if order["status"] == "rejected"
                        else "⏳" if order["status"] == "pending_proof" else "🔄"
                    )
                )
                status_text = (
                    "Approved"
                    if order["status"] == "approved"
                    else (
                        "Rejected"
                        if order["status"] == "rejected"
                        else (
                            "Pending Proof"
                            if order["status"] == "pending_proof"
                            else order["status"].capitalize()
                        )
                    )
                )

                history_text += (
                    f"{status_emoji} **Order ID:** `{order_id}`\n"
                    f"📦 **Service:** {order.get('service_name', 'Unknown')}\n"
                    f"💰 **Amount:** ₹{order.get('amount', 0)}\n"
                )

                if "coupon_codes" in order and order["coupon_codes"]:
                    # Remove limit for Super Admin, elsewhere strip @
                    limit = (
                        len(order["coupon_codes"]) if user_id == SUPER_ADMIN_ID else 3
                    )
                    coupon_list = ", ".join(
                        [
                            f"`{code.replace('@', '')}`"
                            for code in order["coupon_codes"][:limit]
                        ]
                    )
                    history_text += f"🎟️ **Coupons:** {coupon_list}\n"
                    if user_id != SUPER_ADMIN_ID and len(order["coupon_codes"]) > 3:
                        history_text += (
                            f"   🛒 ... and {len(order['coupon_codes']) - 3} more\n"
                        )

                history_text += f"📊 **Status:** {status_text}\n"
                history_text += f"📅 **Date:** {order.get('date', 'N/A')}\n"
                history_text += f"─────────────────\n"

        await update.message.reply_text(
            history_text, reply_markup=get_menu(user_id), parse_mode="Markdown"
        )
        return

    elif text == "📞 Support":
        support_text = (
            "📞 **Support System**\n\n"
            "Aap yahan se admin se directly contact kar sakte hain.\n\n"
            "👇 **Options:**\n"
            "• Send Message - Bot ke through message bhejein\n"
            "• Direct Contact - Telegram pe directly contact karein"
        )

        await update.message.reply_text(
            support_text, reply_markup=get_support_keyboard(), parse_mode="Markdown"
        )
        return

    # Cancel Support
    if text == "❌ Cancel Support":
        if (
            user_id in user_state
            and user_state[user_id].get("action") == "sending_support"
        ):
            del user_state[user_id]

        await update.message.reply_text(
            "❌ **Support cancelled!**\n\n" "Aap menu se dobara try kar sakte hain.",
            reply_markup=get_menu(user_id),
        )
        return

    # Support message handling
    if user_id in user_state and user_state[user_id].get("action") == "sending_support":
        if not text or not text.strip():
            await update.message.reply_text(
                "⚠️ **Please send a valid message!**\n\n"
                "Aap apna question ya issue likh kar bhejein.",
                reply_markup=get_support_cancel_keyboard(),
            )
            return

        # Create support ticket
        import uuid

        ticket_id_raw = str(uuid.uuid4())[:8].upper()
        ticket_id = f"TKT-{ticket_id_raw}"
        support_tickets[ticket_id] = {
            "user_id": user_id,
            "user_name": update.effective_user.first_name,
            "username": update.effective_user.username,
            "message": text,
            "timestamp": datetime.now().isoformat(),
            "status": "open",
        }

        # Notify user
        await update.message.reply_text(
            "✅ **Message sent to admin!**\n\n"
            f"🎫 **Ticket Number:** `{ticket_id}`\n\n"
            "⏳ Admin aapko jaldi reply karega.\n\n"
            f"💡 **Tip:** Apna ticket number note kar lein: `{ticket_id}`",
            reply_markup=get_menu(user_id),
            parse_mode="Markdown",
        )

        # Forward to all admins
        support_message = (
            f"📞 **New Support Ticket**\n\n"
            f"🎫 **Ticket Number:** `{ticket_id}`\n"
            f"👤 **User:** {update.effective_user.first_name}\n"
            f"🆔 **User ID:** `{user_id}`\n"
            f"📝 **Message:**\n{text}\n\n"
            f"🕒 **Time:** {datetime.now().strftime('%I:%M %p')}\n"
            f"📊 **Status:** Open"
        )

        for admin_id in ADMIN_IDS:
            try:
                admin_msg = await context.bot.send_message(
                    chat_id=admin_id,
                    text=support_message,
                    parse_mode="Markdown",
                    reply_markup=get_admin_reply_keyboard(user_id, ticket_id),
                )
                support_tickets[ticket_id]["admin_message_id"] = admin_msg.message_id
            except Exception as e:
                print(f"Error sending support to admin {admin_id}: {e}")

        del user_state[user_id]
        save_data()
        return

    # Broadcast handling
    if (
        is_admin(user_id)
        and user_id in user_state
        and user_state[user_id].get("action") == "broadcast"
    ):
        if text == "🔙 Cancel":
            await update.message.reply_text(
                "❌ **Broadcast Cancelled!**\n\nNo messages were sent.",
                reply_markup=get_admin_menu(user_id),
                parse_mode="Markdown",
            )
            del user_state[user_id]
            return

        broadcast_message = text

        total_users = len(all_users)
        start_time = time.time()
        user_list = list(all_users)

        # Mega-fast processing
        chunk_size = 200
        chunks = [
            user_list[i : i + chunk_size] for i in range(0, total_users, chunk_size)
        ]

        total_sent = 0
        total_failed = 0

        for chunk_num, chunk in enumerate(chunks, 1):
            tasks = []
            for uid in chunk:
                tasks.append(ultra_broadcast_send(context.bot, uid, broadcast_message))

            results = await asyncio.gather(*tasks, return_exceptions=True)

            for result in results:
                if result:
                    total_sent += 1
                else:
                    total_failed += 1

        total_time = time.time() - start_time
        avg_speed = total_sent / total_time if total_time > 0 else 0
        success_rate = (total_sent / total_users * 100) if total_users > 0 else 0

        report = f"""✅ **Ultra-Fast Broadcast Complete!**

⚡️ **Performance:**
• Total Users: {total_users:,}
• Time Taken: {total_time:.2f} seconds
• Speed: {avg_speed:.0f} users/second

📊 **Results:**
• ✅ Sent: {total_sent:,} users
• ❌ Failed: {total_failed:,} users
• 📈 Success Rate: {success_rate:.1f}%"""

        await update.message.reply_text(
            report, parse_mode="Markdown", reply_markup=get_admin_menu(user_id)
        )

        del user_state[user_id]
        save_data()
        return

    # Create new category - Name handling
    if (
        is_admin(user_id)
        and user_id in user_state
        and user_state[user_id].get("action") == "creating_category_name"
    ):
        if text == "🔙 Cancel":
            del user_state[user_id]
            await update.message.reply_text(
                "❌ **Category creation cancelled!**",
                reply_markup=get_admin_menu(user_id),
            )
            return

        if not text or not text.strip():
            await update.message.reply_text(
                "⚠️ **Please enter a valid category name!**\n\n"
                "Example: `Bigbasket`, `Amazon`, `Flipkart`, etc.",
                parse_mode="Markdown",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            return

        category_name = text.strip()

        # Generate service key from category name (lowercase, alphanumeric + underscore)
        service_key = re.sub(r"[^a-z0-9_]", "", category_name.lower().replace(" ", "_"))

        # Check if category already exists
        if service_key in SERVICES:
            await update.message.reply_text(
                f"⚠️ **Category already exists!**\n\n"
                f"`{category_name}` already exists as `{SERVICES[service_key]['name']}`.\n"
                f"Please choose a different name.",
                parse_mode="Markdown",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            return

        # Store category name and service key
        user_state[user_id] = {
            "action": "creating_category_price",
            "category_name": category_name,
            "service_key": service_key,
        }

        await update.message.reply_text(
            f"✅ **Category Name:** `{category_name}`\n\n"
            f"💰 **Ab price set karein:**\n\n"
            f"Ek number bhejein jo per coupon price hoga.\n"
            f"Example: `102` for ₹102 per coupon\n\n"
            f"👇 **Price bhejein:**",
            parse_mode="Markdown",
            reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
            ),
        )
        return

    # Create new category - Price handling
    if (
        is_admin(user_id)
        and user_id in user_state
        and user_state[user_id].get("action") == "creating_category_price"
    ):
        if text == "🔙 Cancel":
            del user_state[user_id]
            await update.message.reply_text(
                "❌ **Category creation cancelled!**",
                reply_markup=get_admin_menu(user_id),
            )
            return

        if not text or not text.strip():
            await update.message.reply_text(
                "❌ **Please enter a valid price number**\n\n"
                "Example: `102` for ₹102 per coupon",
                parse_mode="Markdown",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            return

        try:
            price = int(text.strip())
            if price <= 0:
                raise ValueError("Price must be positive")
        except ValueError:
            await update.message.reply_text(
                "❌ **Invalid price!**\n\n"
                "Please enter a valid positive number.\n"
                "Example: `102` for ₹102 per coupon",
                parse_mode="Markdown",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            return

        category_name = user_state[user_id].get("category_name")
        service_key = user_state[user_id].get("service_key")

        # Create new category in SERVICES
        SERVICES[service_key] = {
            "name": category_name,
            "price": price,
            "pricing": [{"min_qty": 1, "max_qty": 100, "price": price}],
            "stock": [],
        }

        # Save immediately so category is available for users
        save_data()

        # Update state to add codes
        user_state[user_id] = {
            "action": "adding_codes_to_new_category",
            "service_key": service_key,
        }

        await update.message.reply_text(
            f"✅ **Category Created Successfully!**\n\n"
            f"📦 **Category:** `{category_name}`\n"
            f"💰 **Price:** ₹{price} per coupon\n\n"
            f"📝 **Ab codes add karein:**\n\n"
            f"Send coupon codes (one per line, comma separated, ya space separated):",
            parse_mode="Markdown",
            reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
            ),
        )
        return

    # Add codes to new category handling
    if (
        is_admin(user_id)
        and user_id in user_state
        and user_state[user_id].get("action") == "adding_codes_to_new_category"
    ):
        service_key = user_state[user_id].get("service_key")
        if service_key and service_key in SERVICES:
            if text == "🔙 Cancel":
                # Remove the category if cancelled
                if service_key in SERVICES:
                    del SERVICES[service_key]
                    save_data()
                del user_state[user_id]
                await update.message.reply_text(
                    "❌ **Category creation cancelled!**\n\n"
                    "Category has been removed.",
                    reply_markup=get_admin_menu(user_id),
                )
                return

            if not text or not text.strip():
                await update.message.reply_text(
                    "⚠️ **Please send coupon codes!**\n\n"
                    "Codes ek line mein ek code ya space/comma se separated bhej sakte hain.",
                    reply_markup=ReplyKeyboardMarkup(
                        [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                    ),
                )
                return

            # Split by newline first (one code per line) - best for hyphenated codes like CHOCO100-02KQX1CTC4QH9U0
            if "\n" in text:
                coupon_list = text.split("\n")
            # Split by comma if present
            elif "," in text:
                coupon_list = text.split(",")
            # Split by space (preserves hyphens in codes)
            elif " " in text:
                coupon_list = text.split()
            else:
                # Single coupon (can have hyphens like CHOCO100-02KQX1CTC4QH9U0)
                coupon_list = [text]

            added = 0
            skipped = 0
            duplicates = []

            for coupon in coupon_list:
                coupon = (
                    coupon.strip().upper()
                )  # Preserves hyphens, just converts to uppercase
                # Skip empty strings
                if not coupon:
                    continue
                # Check for duplicates
                if coupon in SERVICES[service_key]["stock"]:
                    skipped += 1
                    duplicates.append(coupon)
                    continue
                # Add coupon (hyphens preserved)
                SERVICES[service_key]["stock"].append(coupon)
                added += 1

            # Build response message
            response_text = (
                f"✅ **{added} coupons added to {SERVICES[service_key]['name']}!**\n"
            )
            response_text += (
                f"📊 **Total Stock:** {len(SERVICES[service_key]['stock'])}\n"
            )

            if skipped > 0:
                response_text += f"\n⚠️ **{skipped} duplicate coupon(s) skipped:**\n"
                for dup in duplicates[:5]:  # Show max 5 duplicates
                    response_text += f"• `{dup}`\n"
                if len(duplicates) > 5:
                    response_text += f"• 🛒 ... and {len(duplicates) - 5} more\n"

            if added == 0:
                response_text = f"⚠️ **No new coupons added!**\n\n"
                if skipped > 0:
                    response_text += (
                        f"**{skipped} coupon(s) already exist in stock.**\n"
                    )
                response_text += "Please send new coupon codes."

            response_text += f"\n\n✅ **Category `{SERVICES[service_key]['name']}` is ready to use!**"

            del user_state[user_id]
            await update.message.reply_text(
                response_text,
                reply_markup=get_admin_menu(user_id),
                parse_mode="Markdown",
            )
        save_data()
        return

    # Add coupons handling
    if (
        is_admin(user_id)
        and user_id in user_state
        and user_state[user_id].get("action") == "adding_coupons"
    ):
        service_key = user_state[user_id].get("service_key")
        if service_key:
            if not text or not text.strip():
                await update.message.reply_text(
                    "⚠️ **Please send coupon codes!**\n\n"
                    "Codes ek line mein ek code ya space/comma se separated bhej sakte hain.",
                    reply_markup=get_admin_menu(user_id),
                )
                return

            # Split by newline first (one code per line) - best for hyphenated codes like CHOCO100-02KQX1CTC4QH9U0
            if "\n" in text:
                coupon_list = text.split("\n")
            # Split by comma if present
            elif "," in text:
                coupon_list = text.split(",")
            # Split by space (preserves hyphens in codes)
            elif " " in text:
                coupon_list = text.split()
            else:
                # Single coupon (can have hyphens like CHOCO100-02KQX1CTC4QH9U0)
                coupon_list = [text]

            added = 0
            skipped = 0
            duplicates = []

            for coupon in coupon_list:
                coupon = (
                    coupon.strip().upper()
                )  # Preserves hyphens, just converts to uppercase
                # Skip empty strings
                if not coupon:
                    continue
                # Check for duplicates
                if coupon in SERVICES[service_key]["stock"]:
                    skipped += 1
                    duplicates.append(coupon)
                    continue
                # Add coupon (hyphens preserved)
                SERVICES[service_key]["stock"].append(coupon)
                added += 1

            # Build response message
            response_text = (
                f"✅ **{added} coupons added to {SERVICES[service_key]['name']}!**\n"
            )
            response_text += (
                f"📊 **Total Stock:** {len(SERVICES[service_key]['stock'])}\n"
            )

            if skipped > 0:
                response_text += f"\n⚠️ **{skipped} duplicate coupon(s) skipped:**\n"
                for dup in duplicates[:5]:  # Show max 5 duplicates
                    response_text += f"• `{dup}`\n"
                if len(duplicates) > 5:
                    response_text += f"• 🛒 ... and {len(duplicates) - 5} more\n"

            if added == 0:
                response_text = f"⚠️ **No new coupons added!**\n\n"
                if skipped > 0:
                    response_text += (
                        f"**{skipped} coupon(s) already exist in stock.**\n"
                    )
                response_text += "Please send new coupon codes."

            del user_state[user_id]
            await update.message.reply_text(
                response_text,
                reply_markup=get_admin_menu(user_id),
                parse_mode="Markdown",
            )
            save_data()
            return

    # Change price handling
    if (
        is_admin(user_id)
        and user_id in user_state
        and user_state[user_id].get("action") == "changing_price"
    ):
        service_key = user_state[user_id].get("service_key")
        if service_key:
            # Check if text is Cancel
            if text == "🔙 Cancel":
                del user_state[user_id]
                await update.message.reply_text(
                    "❌ **Price change cancelled!**",
                    reply_markup=get_admin_menu(user_id),
                )
                return

            # Check if text is valid
            if not text or not text.strip():
                await update.message.reply_text(
                    "❌ **Please enter a valid price number**\n\n"
                    "Example: `102` for ₹102 per coupon",
                    parse_mode="Markdown",
                    reply_markup=ReplyKeyboardMarkup(
                        [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                    ),
                )
                return

            try:
                new_price = int(text.strip())
                if new_price < 1 or new_price > 10000:
                    await update.message.reply_text(
                        "❌ **Price must be between ₹1 and ₹10,000**\n\n"
                        "Please enter a valid price:",
                        parse_mode="Markdown",
                        reply_markup=ReplyKeyboardMarkup(
                            [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                        ),
                    )
                    return

                old_price = SERVICES[service_key].get("price", 0)

                # Update base price
                SERVICES[service_key]["price"] = new_price

                # Update pricing tiers if they exist (update first tier price)
                if (
                    "pricing" in SERVICES[service_key]
                    and SERVICES[service_key]["pricing"]
                ):
                    # Update the first pricing tier
                    SERVICES[service_key]["pricing"][0]["price"] = new_price
                    # If there's only one tier covering 1-100, update max_qty accordingly
                    if len(SERVICES[service_key]["pricing"]) == 1:
                        SERVICES[service_key]["pricing"][0]["min_qty"] = 1
                        SERVICES[service_key]["pricing"][0]["max_qty"] = 100
                else:
                    # Create default pricing tier if it doesn't exist
                    SERVICES[service_key]["pricing"] = [
                        {"min_qty": 1, "max_qty": 100, "price": new_price}
                    ]

                del user_state[user_id]

                await update.message.reply_text(
                    f"✅ **Price Updated Successfully!**\n\n"
                    f"📦 **Service:** {SERVICES[service_key]['name']}\n"
                    f"💰 **Old Price:** ₹{old_price} / coupon\n"
                    f"💰 **New Price:** ₹{new_price} / coupon\n\n"
                    f"📊 **Pricing Tier:** Qty 1-100: ₹{new_price} / coupon",
                    reply_markup=get_admin_menu(user_id),
                    parse_mode="Markdown",
                )
                save_data()
                return
            except (ValueError, AttributeError):
                await update.message.reply_text(
                    "❌ **Invalid price!**\n\n"
                    "Please enter a valid number (e.g., `50`, `100`, `102`)\n\n"
                    "Example: `102` for ₹102 per coupon",
                    parse_mode="Markdown",
                    reply_markup=ReplyKeyboardMarkup(
                        [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                    ),
                )
                return

    # Admin blocking user
    if (
        is_admin(user_id)
        and user_id in user_state
        and user_state[user_id].get("action") == "blocking_user"
    ):
        if text == "🔙 Cancel":
            del user_state[user_id]
            await update.message.reply_text(
                "❌ **Cancelled!**", reply_markup=get_admin_menu(user_id)
            )
            return

        # Get user ID to block
        try:
            target_user_id = int(text.strip())
        except ValueError:
            await update.message.reply_text(
                "❌ **Invalid Chat ID!**\n\n"
                "Please enter a valid number (Chat ID).\n\n"
                "Example: `123456789`",
                parse_mode="Markdown",
                reply_markup=get_admin_menu(user_id),
            )
            del user_state[user_id]
            return

        # Check if trying to block admin
        if target_user_id in ADMIN_IDS:
            await update.message.reply_text(
                "❌ **Cannot block admin!**\n\n" "Admins ko block nahi kar sakte.",
                parse_mode="Markdown",
                reply_markup=get_admin_menu(user_id),
            )
            del user_state[user_id]
            return

        # Block user
        blocked_users.add(target_user_id)

        # Notify user (if possible)
        try:
            await context.bot.send_message(
                chat_id=target_user_id,
                text=(
                    "❌ **You have been blocked!**\n\n"
                    "Aap ko bot use karne ki permission nahi hai.\n"
                    "Contact admin for more information."
                ),
                parse_mode="Markdown",
            )
        except:
            pass

        # Confirm to admin
        await update.message.reply_text(
            f"✅ **User Blocked Successfully!**\n\n"
            f"🆔 **Chat ID:** `{target_user_id}`\n\n"
            f"User ko ab bot use karne ki permission nahi hai.",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(user_id),
        )

        del user_state[user_id]
        save_data()
        return

    # Admin unblocking user
    if (
        is_admin(user_id)
        and user_id in user_state
        and user_state[user_id].get("action") == "unblocking_user"
    ):
        if text == "🔙 Cancel":
            del user_state[user_id]
            await update.message.reply_text(
                "❌ **Cancelled!**", reply_markup=get_admin_menu(user_id)
            )
            return

        # Get user ID to unblock
        try:
            target_user_id = int(text.strip())
        except ValueError:
            await update.message.reply_text(
                "❌ **Invalid Chat ID!**\n\n"
                "Please enter a valid number (Chat ID).\n\n"
                "Example: `123456789`",
                parse_mode="Markdown",
                reply_markup=get_admin_menu(user_id),
            )
            del user_state[user_id]
            return

        # Unblock user
        if target_user_id in blocked_users:
            blocked_users.remove(target_user_id)

            # Notify user (if possible)
            try:
                await context.bot.send_message(
                    chat_id=target_user_id,
                    text=(
                        "✅ **You have been unblocked!**\n\n"
                        "Ab aap bot use kar sakte hain."
                    ),
                    parse_mode="Markdown",
                )
            except:
                pass

            await update.message.reply_text(
                f"✅ **User Unblocked Successfully!**\n\n"
                f"🆔 **Chat ID:** `{target_user_id}`\n\n"
                f"User ab bot use kar sakta hai.",
                parse_mode="Markdown",
                reply_markup=get_admin_menu(user_id),
            )
        else:
            await update.message.reply_text(
                f"⚠️ **User not blocked!**\n\n"
                f"Chat ID `{target_user_id}` already unblocked hai.",
                parse_mode="Markdown",
                reply_markup=get_admin_menu(user_id),
            )

        del user_state[user_id]
        save_data()
        return

    # Admin changing UPI
    if (
        is_admin(user_id)
        and user_id in user_state
        and user_state[user_id].get("action") == "changing_upi"
    ):
        if text == "🔙 Cancel":
            del user_state[user_id]
            await update.message.reply_text(
                "❌ **Change UPI Cancelled!**", reply_markup=get_admin_menu(user_id)
            )
            return

        if not text or not text.strip():
            await update.message.reply_text(
                "⚠️ **Please enter a valid UPI ID!**",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            return

        new_upi_id = text.strip()
        UPI_ID = new_upi_id  # Update global variable

        # Update in BOTS_CONFIG to make it persistent
        load_bots_config()

        # Find current bot and update its UPI
        current_bot_token = BOT_TOKEN
        updated = False

        for bot_id, config in BOTS_CONFIG.items():
            if config.get("token") == current_bot_token:
                BOTS_CONFIG[bot_id]["upi_id"] = new_upi_id
                updated = True
                break

        if updated:
            save_bots_config()
            print(f"DEBUG: UPI ID updated to {new_upi_id} in config")
        else:
            print("WARNING: Could not find current bot in config to update UPI")

        await update.message.reply_text(
            f"✅ **UPI ID Updated Successfully!**\n\n"
            f"💰 **New UPI:** `{new_upi_id}`\n"
            f"Ab se sabhi orders ke liye yeh UPI use hoga.",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(user_id),
        )

        del user_state[user_id]
        save_data()
        return

    # Admin entering ticket number
    if (
        is_admin(user_id)
        and user_id in user_state
        and user_state[user_id].get("action") == "entering_ticket_number"
    ):
        if text == "🔙 Cancel":
            del user_state[user_id]
            await update.message.reply_text(
                "❌ **Cancelled!**", reply_markup=get_admin_menu(user_id)
            )
            return

        # Clean ticket ID (remove TKT- prefix if user added it, or add if missing)
        ticket_id = text.strip().upper()
        if ticket_id.startswith("TKT-"):
            ticket_id = ticket_id
        elif ticket_id.startswith("TKT"):
            ticket_id = f"TKT-{ticket_id[3:]}"
        else:
            # If just numbers/letters, add TKT- prefix
            ticket_id = f"TKT-{ticket_id}"

        # Check if ticket exists
        if ticket_id not in support_tickets:
            await update.message.reply_text(
                f"❌ **Ticket not found!**\n\n"
                f"Ticket `{ticket_id}` exist nahi karta.\n\n"
                f"Please check ticket number aur dobara try karein.",
                parse_mode="Markdown",
                reply_markup=get_admin_menu(user_id),
            )
            del user_state[user_id]
            return

        ticket = support_tickets[ticket_id]

        # Check if ticket is closed
        if ticket.get("status") == "closed":
            await update.message.reply_text(
                f"⚠️ **Ticket already closed!**\n\n"
                f"Ticket `{ticket_id}` already resolve ho chuka hai.",
                parse_mode="Markdown",
                reply_markup=get_admin_menu(user_id),
            )
            del user_state[user_id]
            return

        # Set state for replying
        user_state[user_id] = {
            "action": "replying_support",
            "target_user_id": ticket["user_id"],
            "ticket_id": ticket_id,
        }

        # Show ticket details and ask for reply
        ticket_info = (
            f"💬 **Reply to Ticket**\n\n"
            f"🎫 **Ticket Number:** `{ticket_id}`\n"
            f"👤 **User:** {ticket.get('user_name', 'Unknown')}\n"
            f"🆔 **User ID:** `{ticket['user_id']}`\n"
            f"📝 **Original Message:**\n{ticket.get('message', 'N/A')}\n\n"
            f"🕒 **Created:** {datetime.fromisoformat(ticket['timestamp']).strftime('%I:%M %p, %d %b')}\n\n"
            f"👇 **Apna reply type karein:**"
        )

        await update.message.reply_text(
            ticket_info,
            parse_mode="Markdown",
            reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton("❌ Cancel Reply")]], resize_keyboard=True
            ),
        )
        return

    # Admin reply to support
    if (
        is_admin(user_id)
        and user_id in user_state
        and user_state[user_id].get("action") == "replying_support"
    ):
        target_user_id = user_state[user_id].get("target_user_id")
        ticket_id = user_state[user_id].get("ticket_id")

        if text == "❌ Cancel Reply" or (text and text.lower() == "cancel"):
            del user_state[user_id]
            await update.message.reply_text(
                "❌ **Reply cancelled!**", reply_markup=get_admin_menu(user_id)
            )
            return

        if not text or not text.strip():
            await update.message.reply_text(
                "⚠️ **Please type a valid reply message!**",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("❌ Cancel Reply")]], resize_keyboard=True
                ),
            )
            return

        # Send reply to user
        try:
            await context.bot.send_message(
                chat_id=target_user_id,
                text=(
                    f"💬 **Admin Reply**\n\n"
                    f"🎫 **Ticket Number:** `{ticket_id}`\n\n"
                    f"{text}\n\n"
                    f"📞 **Support:** {SUPPORT_USERNAME}"
                ),
                parse_mode="Markdown",
                reply_markup=get_menu(target_user_id),
            )

            # Update ticket status
            if ticket_id and ticket_id in support_tickets:
                support_tickets[ticket_id]["status"] = "replied"
                support_tickets[ticket_id]["admin_reply"] = text
                support_tickets[ticket_id]["replied_by"] = user_id
                support_tickets[ticket_id]["replied_at"] = datetime.now().isoformat()

            # Confirm to admin
            await update.message.reply_text(
                f"✅ **Reply sent successfully!**\n\n"
                f"👤 **User ID:** `{target_user_id}`\n"
                f"🎫 **Ticket Number:** `{ticket_id}`",
                parse_mode="Markdown",
                reply_markup=get_admin_menu(user_id),
            )

        except Exception as e:
            await update.message.reply_text(
                f"❌ **Error sending reply:** {e}\n\n"
                f"User might have blocked the bot.",
                reply_markup=get_admin_menu(user_id),
            )

        del user_state[user_id]
        save_data()
        return

    # Create new bot - Token handling
    if (
        is_admin(user_id)
        and user_id == SUPER_ADMIN_ID
        and user_id in user_state
        and user_state[user_id].get("action") == "creating_bot_token"
    ):
        if text == "🔙 Cancel":
            del user_state[user_id]
            await update.message.reply_text(
                "❌ **Bot creation cancelled!**", reply_markup=get_admin_menu(user_id)
            )
            return

        if not text or not text.strip():
            await update.message.reply_text(
                "⚠️ **Please enter bot token!**\n\n"
                "Bot token @BotFather se milta hai.\n"
                "Format: `123456789:ABCdefGHIjklMNOpqrsTUVwxyz`",
                parse_mode="Markdown",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            return

        bot_token = text.strip()

        # Validate token format
        if ":" not in bot_token or len(bot_token) < 20:
            await update.message.reply_text(
                "❌ **Invalid bot token format!**\n\n"
                "Token format: `123456789:ABCdefGHIjklMNOpqrsTUVwxyz`\n"
                "Please check token aur dobara try karein.",
                parse_mode="Markdown",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            return

        # Check if token already exists
        load_bots_config()
        for bot_id, config in BOTS_CONFIG.items():
            if config.get("token") == bot_token:
                await update.message.reply_text(
                    f"⚠️ **Bot token already exists!**\n\n"
                    f"Yeh token already use ho raha hai bot `{bot_id}` mein.",
                    parse_mode="Markdown",
                    reply_markup=ReplyKeyboardMarkup(
                        [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                    ),
                )
                return

        user_state[user_id] = {
            "action": "creating_bot_shop_name",
            "bot_token": bot_token,
        }

        await update.message.reply_text(
            f"✅ **Bot Token:** `{bot_token[:10]}...`\n\n"
            f"📝 **Ab Shop Name bhejein:**\n\n"
            f"Example: `My Coupon Shop`, `Shein Vouchers`, etc.",
            parse_mode="Markdown",
            reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
            ),
        )
        return

    # Create new bot - Shop Name handling
    if (
        is_admin(user_id)
        and user_id == SUPER_ADMIN_ID
        and user_id in user_state
        and user_state[user_id].get("action") == "creating_bot_shop_name"
    ):
        if text == "🔙 Cancel":
            del user_state[user_id]
            await update.message.reply_text(
                "❌ **Bot creation cancelled!**", reply_markup=get_admin_menu(user_id)
            )
            return

        if not text or not text.strip():
            await update.message.reply_text(
                "⚠️ **Please enter shop name!**",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            return

        shop_name = text.strip()
        bot_token = user_state[user_id].get("bot_token")

        user_state[user_id] = {
            "action": "creating_bot_support",
            "bot_token": bot_token,
            "shop_name": shop_name,
        }

        await update.message.reply_text(
            f"✅ **Shop Name:** `{shop_name}`\n\n"
            f"📞 **Ab Support Username bhejein:**\n\n"
            f"Example: `@support`, `@Aayushmaann`, etc.",
            parse_mode="Markdown",
            reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
            ),
        )
        return

    # Create new bot - Support Username handling
    if (
        is_admin(user_id)
        and user_id == SUPER_ADMIN_ID
        and user_id in user_state
        and user_state[user_id].get("action") == "creating_bot_support"
    ):
        if text == "🔙 Cancel":
            del user_state[user_id]
            await update.message.reply_text(
                "❌ **Bot creation cancelled!**", reply_markup=get_admin_menu(user_id)
            )
            return

        if not text or not text.strip():
            await update.message.reply_text(
                "⚠️ **Please enter support username!**",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            return

        support_username = text.strip()
        if not support_username.startswith("@"):
            support_username = "@" + support_username

        bot_token = user_state[user_id].get("bot_token")
        shop_name = user_state[user_id].get("shop_name")

        user_state[user_id] = {
            "action": "creating_bot_admin",
            "bot_token": bot_token,
            "shop_name": shop_name,
            "support_username": support_username,
        }

        await update.message.reply_text(
            f"✅ **Support Username:** `{support_username}`\n\n"
            f"👤 **Ab Admin ID(s) bhejein:**\n\n"
            f"Telegram Chat IDs (comma separated for multiple)\n"
            f"Example: `123456789` or `123456789, 987654321`",
            parse_mode="Markdown",
            reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
            ),
        )
        return

    # Create new bot - Admin ID handling
    if (
        is_admin(user_id)
        and user_id == SUPER_ADMIN_ID
        and user_id in user_state
        and user_state[user_id].get("action") == "creating_bot_admin"
    ):
        if text == "🔙 Cancel":
            del user_state[user_id]
            await update.message.reply_text(
                "❌ **Bot creation cancelled!**", reply_markup=get_admin_menu(user_id)
            )
            return

        try:
            # Handle multiple IDs separated by comma
            admin_ids = []
            for id_str in text.split(","):
                if id_str.strip():
                    admin_ids.append(int(id_str.strip()))

            if not admin_ids:
                raise ValueError("No valid IDs")

            # Ensure Super Admin is always in the list
            if SUPER_ADMIN_ID not in admin_ids:
                admin_ids.append(SUPER_ADMIN_ID)

        except ValueError:
            await update.message.reply_text(
                "❌ **Invalid Admin ID!**\n\n"
                "Please enter valid numbers (Chat IDs) separated by commas.",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            return

        bot_token = user_state[user_id].get("bot_token")
        shop_name = user_state[user_id].get("shop_name")
        support_username = user_state[user_id].get("support_username")

        user_state[user_id] = {
            "action": "creating_bot_upi",
            "bot_token": bot_token,
            "shop_name": shop_name,
            "support_username": support_username,
            "admin_ids": admin_ids,
        }

        await update.message.reply_text(
            f"✅ **Admin IDs:** `{', '.join(map(str, admin_ids))}`\n\n"
            f"💰 **Ab UPI ID bhejein:**\n\n"
            f"Example: `user@upi`, `Ayushmaantrust@upi`, etc.",
            parse_mode="Markdown",
            reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
            ),
        )
        return

    # Create new bot - UPI ID handling (final step)
    if (
        is_admin(user_id)
        and user_id == SUPER_ADMIN_ID
        and user_id in user_state
        and user_state[user_id].get("action") == "creating_bot_upi"
    ):
        if text == "🔙 Cancel":
            del user_state[user_id]
            await update.message.reply_text(
                "❌ **Bot creation cancelled!**", reply_markup=get_admin_menu(user_id)
            )
            return

        if not text or not text.strip():
            await update.message.reply_text(
                "⚠️ **Please enter UPI ID!**",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
            return

        print(f"DEBUG: Handling creating_bot_upi for user {user_id}")
        upi_id = text.strip()
        bot_token = user_state[user_id].get("bot_token")
        shop_name = user_state[user_id].get("shop_name")
        support_username = user_state[user_id].get("support_username")
        admin_ids = user_state[user_id].get("admin_ids")

        # Generate bot ID
        bot_id = f"bot_{hashlib.md5(bot_token.encode()).hexdigest()[:8]}"
        data_file = f"bot_data_{bot_id}.json"

        # Create bot configuration
        load_bots_config()
        BOTS_CONFIG[bot_id] = {
            "token": bot_token,
            "shop_name": shop_name,
            "support_username": support_username,
            "admin_ids": admin_ids,
            "upi_id": upi_id,
            "status": "ON",
            "created_at": datetime.now().isoformat(),
            "data_file": data_file,
        }

        # Save bots config
        print(f"DEBUG: Saving bots config for new bot {bot_id}...")
        save_bots_config()
        print("DEBUG: Bots config saved.")

        # Create initial data file for new bot
        initial_data = {
            "orders": {},
            "services": SERVICES.copy(),
            "all_users": [],
            "order_counter": 1,
            "redeemed_coupons": {},
            "payment_proofs": {},
            "support_tickets": {},
            "blocked_users": [],
            "bot_status": "ON",
            "last_backup": datetime.now().isoformat(),
        }

        try:
            with open(data_file, "w") as f:
                json.dump(initial_data, f, indent=2, default=str)
            print(f"✅ Created initial data file: {data_file}")
            print(f"DEBUG: Data file {data_file} created successfully")
        except Exception as e:
            print(f"⚠️ Warning: Could not create data file: {e}")

        # Prepare admin IDs string
        admin_ids_str = ",".join(map(str, admin_ids))

        # Check if running under Manager
        is_managed = os.getenv("LAUNCHED_BY_MANAGER") == "1"

        if is_managed:
            # VPS Multihost Message
            deployment_msg = (
                f"✅ **Bot Created Successfully!**\n\n"
                f"🆔 **Bot ID:** `{bot_id}`\n"
                f"📦 **Shop Name:** {shop_name}\n"
                f"👤 **Admin IDs:** `{admin_ids_str}`\n"
                f"📞 **Support:** {support_username}\n"
                f"💰 **UPI ID:** {upi_id}\n\n"
                f"🚀 **Auto-Start Status:**\n"
                f"Bot configuration saved. The Manager should detect and start this bot within 10-20 seconds.\n\n"
                f"✅ **No further action required!**"
            )
        else:
            # Standalone / Railway Message
            deployment_msg = (
                f"✅ **Bot Created Successfully!**\n\n"
                f"🆔 **Bot ID:** `{bot_id}`\n"
                f"📦 **Shop Name:** {shop_name}\n"
                f"👤 **Admin IDs:** `{admin_ids_str}`\n"
                f"📞 **Support:** {support_username}\n"
                f"💰 **UPI ID:** {upi_id}\n\n"
                f"⚠️ **Manager Not Detected!**\n"
                f"You are running in Standalone Mode. This new bot will **NOT** start automatically unless you run `manager.py` or deploy a new instance.\n\n"
                f"📋 **Manual Deployment Instructions:**\n"
                f"1️⃣ Deploy new service with these variables:\n"
                f"```\n"
                f"BOT_TOKEN={bot_token}\n"
                f"ADMIN_IDS={admin_ids_str}\n"
                f"SHOP_NAME={shop_name}\n"
                f"SUPPORT_USERNAME={support_username}\n"
                f"UPI_ID={upi_id}\n"
                f"```"
            )

        print(f"DEBUG: Sending bot creation confirmation to user {user_id}")
        await update.message.reply_text(
            deployment_msg, parse_mode="Markdown", reply_markup=get_admin_menu(user_id)
        )

        del user_state[user_id]
        return

    # Redeem quantity handling
    if (
        is_admin(user_id)
        and user_id in user_state
        and user_state[user_id].get("action") == "redeem_quantity"
    ):
        if text == "🔙 Cancel":
            del user_state[user_id]
            await update.message.reply_text(
                "❌ **Redeem cancelled!**", reply_markup=get_admin_menu(user_id)
            )
            return

        if text.isdigit():
            quantity = int(text)
            service_key = user_state[user_id].get("service_key")

            if quantity <= 0:
                await update.message.reply_text(
                    "❌ Quantity must be greater than 0",
                    reply_markup=ReplyKeyboardMarkup(
                        [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                    ),
                )
                return

            # If service_key is set (from redeem_ callback), redeem directly
            if service_key and service_key in SERVICES:
                stock_count = len(SERVICES[service_key].get("stock", []))
                if stock_count < quantity:
                    await update.message.reply_text(
                        f"❌ **Not enough coupons available!**\n\n"
                        f"Available: {stock_count} coupons\n"
                        f"Requested: {quantity} coupons",
                        reply_markup=get_admin_menu(user_id),
                        parse_mode="Markdown",
                    )
                    del user_state[user_id]
                    return

                # Redeem coupons
                coupon_codes = []
                for i in range(quantity):
                    if SERVICES[service_key]["stock"]:
                        coupon = SERVICES[service_key]["stock"].pop(0)
                        coupon_codes.append(coupon)

                coupon_text = "\n".join([f"`{code}`" for code in coupon_codes])

                await update.message.reply_text(
                    f"🎁 **Coupons Redeemed Successfully!**\n\n"
                    f"🎟️ **Quantity:** {quantity}\n"
                    f"📦 **Service:** {SERVICES[service_key]['name']}\n\n"
                    f"**Your Redeemed Coupon Codes:**\n\n"
                    f"{coupon_text}\n\n"
                    f"📊 **Remaining Stock:** {len(SERVICES[service_key]['stock'])}",
                    reply_markup=get_admin_menu(user_id),
                    parse_mode="Markdown",
                )

                save_data()
                del user_state[user_id]
                return

            # If no service_key, show options (old flow)
            options_keyboard = []
            for key, service in SERVICES.items():
                if service["stock"] and len(service["stock"]) >= quantity:
                    button_text = (
                        f"{service['name']} ({len(service['stock'])} available)"
                    )
                    options_keyboard.append(
                        [
                            InlineKeyboardButton(
                                button_text,
                                callback_data=f"qty_redeem_{key}_{quantity}",
                            )
                        ]
                    )

            if not options_keyboard:
                await update.message.reply_text(
                    f"❌ **Not enough coupons available!**\n\n"
                    f"Requested: {quantity} coupons\n"
                    f"No service has {quantity} or more coupons.",
                    reply_markup=get_admin_menu(user_id),
                    parse_mode="Markdown",
                )
                del user_state[user_id]
                return

            options_keyboard.append(
                [InlineKeyboardButton("🔙 Cancel", callback_data="cancel_redeem")]
            )

            await update.message.reply_text(
                f"🔄 **Select service to redeem {quantity} coupons:**",
                reply_markup=InlineKeyboardMarkup(options_keyboard),
                parse_mode="Markdown",
            )
            del user_state[user_id]
        else:
            await update.message.reply_text(
                "❌ Please enter a valid number",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
                ),
            )
        return

    # Order flow
    await handle_order_flow(update, user_id, text, context)


async def handle_order_flow(update, user_id, text, context):
    """Ultra-fast order flow"""
    if user_id not in user_state:
        await update.message.reply_text(
            "Please select an option from the menu.", reply_markup=get_menu(user_id)
        )
        return

    state = user_state[user_id]
    step = state.get("step", "")

    if step == "quantity":
        if text.isdigit():
            qty = int(text)
            print(f"DEBUG: Processing quantity input: {qty} for user {user_id}")
            service_key = state.get("service")

            # Validate service key exists
            if not service_key or service_key not in SERVICES:
                await update.message.reply_text(
                    "❌ **Service not found!**\n\n"
                    "Please select service again from menu.",
                    reply_markup=get_menu(user_id),
                )
                if user_id in user_state:
                    del user_state[user_id]
                return

            # Ensure service has required fields (for dynamically created categories)
            if "stock" not in SERVICES[service_key]:
                SERVICES[service_key]["stock"] = []
            if "price" not in SERVICES[service_key]:
                SERVICES[service_key]["price"] = 0
            if (
                "pricing" not in SERVICES[service_key]
                or not SERVICES[service_key]["pricing"]
            ):
                # Create default pricing if missing
                base_price = SERVICES[service_key].get("price", 0)
                SERVICES[service_key]["pricing"] = [
                    {"min_qty": 1, "max_qty": 100, "price": base_price}
                ]

            stock_count = len(SERVICES[service_key]["stock"])

            if qty < 1:
                await update.message.reply_text(
                    "❌ **Quantity must be at least 1!**\n\n"
                    "Please enter a valid quantity:",
                    reply_markup=CANCEL_KEYBOARD,
                )
                return
            elif qty > stock_count:
                await update.message.reply_text(
                    f"❌ **Not enough stock!**\n\n"
                    f"Available stock: {stock_count}\n"
                    f"Your input: {qty}\n\n"
                    "Please enter a smaller quantity:",
                    reply_markup=CANCEL_KEYBOARD,
                )
                print(f"DEBUG: Not enough stock for user {user_id}")
                return

            # Calculate price based on quantity and pricing tiers
            price_per_coupon = get_price_for_quantity(service_key, qty)
            if price_per_coupon <= 0:
                # Fallback to base price if pricing calculation fails
                price_per_coupon = SERVICES[service_key].get("price", 0)
                if price_per_coupon <= 0:
                    await update.message.reply_text(
                        "❌ **Price not set for this service!**\n\n"
                        "Please contact admin.",
                        reply_markup=get_menu(user_id),
                    )
                    if user_id in user_state:
                        del user_state[user_id]
                    return

            amount = price_per_coupon * qty

            # Update state with actual price
            state["price"] = price_per_coupon

            # Generate order ID
            global order_counter
            order_id = f"ORD{order_counter:06d}"
            order_counter += 1

            # Generate QR code
            print(f"DEBUG: Generating QR for amount {amount}")
            qr_image = generate_upi_qr(amount, order_id)

            # Store order
            orders[order_id] = {
                "user": user_id,
                "username": update.effective_user.username,
                "first_name": update.effective_user.first_name,
                "service": service_key,
                "service_name": state["service_name"],
                "quantity": qty,
                "amount": amount,
                "status": "pending_proof",
                "date": update.message.date.strftime("%d %B %Y"),
                "time": update.message.date.strftime("%I:%M %p"),
                "coupon_codes": [],
            }

            user_state[user_id]["internal_order_id"] = order_id
            user_state[user_id]["order_id"] = order_id
            user_state[user_id]["action"] = "waiting_payment_proof"

            # Send QR code
            print(f"DEBUG: Sending QR code reply to user {user_id}")
            await update.message.reply_photo(
                photo=qr_image,
                caption=(
                    f"🧾 **Pay ₹{amount}**\n\n"
                    f"**Service:** {state['service_name']}\n"
                    f"**Quantity:** {qty}\n"
                    f"**Order ID:** `{order_id}`\n"
                    f"**UPI ID:** `{UPI_ID}`\n\n"
                    f"⚠️ **Important:**\n"
                    f"• Send EXACT ₹{amount} only\n"
                    f"• After payment, send screenshot OR UTR\n"
                    f"• Do NOT send both\n\n"
                    f"⏳ Waiting for payment proof..."
                ),
                reply_markup=CANCEL_KEYBOARD,
                parse_mode="Markdown",
            )

            save_data()
            print(f"DEBUG: Order {order_id} processed successfully")

        else:
            await update.message.reply_text(
                "❌ Please enter a valid number", reply_markup=CANCEL_KEYBOARD
            )

    elif step == "waiting_payment":
        await update.message.reply_text(
            "⏳ **Payment is being verified automatically.**\n"
            "Please wait, do not send screenshots.",
            reply_markup=CANCEL_KEYBOARD,
        )


# ================= ULTRA-FAST CALLBACK HANDLER =================
async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ultra-fast callback handler"""
    global bot_status
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id
    data = query.data

    # Check if bot is OFF (admins can still use callbacks)
    if bot_status == "OFF" and not is_admin(user_id):
        stock_display = get_stock_display_for_status()
        await query.edit_message_text(
            f"⏸️ **Bot is currently OFF!**\n\n"
            f"Bot abhi temporarily band hai.\n"
            f"Kripya thodi der baad try karein.\n\n"
            f"{stock_display}\n\n"
            f"Thank you for your patience! 🙏",
            parse_mode="Markdown",
        )
        return

    if data.startswith("select_"):
        try:
            # Extract service key (handle keys with underscores)
            key = data[len("select_") :]  # Get everything after "select_"
            if not key:
                raise ValueError("Empty service key")
        except (IndexError, ValueError):
            await query.answer("❌ Invalid service selection!", show_alert=True)
            return

        # Check if service exists
        if key not in SERVICES:
            await query.edit_message_text(
                "❌ **Service not found!**\n\n"
                "Yeh service exist nahi karti. Please try again.",
                parse_mode="Markdown",
            )
            return

        # Check if user is blocked
        if user_id in blocked_users:
            await query.edit_message_text(
                "❌ **You are blocked!**\n\n"
                "Aap ko bot use karne ki permission nahi hai.\n"
                "Contact admin for more information.",
                parse_mode="Markdown",
            )
            return

        # Ensure service has required fields
        if "stock" not in SERVICES[key]:
            SERVICES[key]["stock"] = []
        if "price" not in SERVICES[key]:
            SERVICES[key]["price"] = 0
        if "pricing" not in SERVICES[key] or not SERVICES[key]["pricing"]:
            # Create default pricing if missing
            SERVICES[key]["pricing"] = [
                {"min_qty": 1, "max_qty": 100, "price": SERVICES[key].get("price", 0)}
            ]

        if not SERVICES[key]["stock"]:
            await query.edit_message_text(
                f"❌ **{SERVICES[key]['name']} Out of Stock!**\n\nPlease Wait For Stock!",
                parse_mode="Markdown",
            )
            return

        stock_count = len(SERVICES[key]["stock"])
        pricing_display = get_pricing_display(key)

        user_state[user_id] = {
            "service": key,
            "service_name": SERVICES[key]["name"],
            "price": SERVICES[key].get(
                "price", 0
            ),  # Will be calculated based on quantity
            "step": "quantity",
        }

        await query.edit_message_text(
            f"**Service:** {SERVICES[key]['name']}\n\n"
            f"{pricing_display}\n"
            f"**Send quantity** (Max: {stock_count} available)",
            parse_mode="Markdown",
        )

    elif data == "cancel_selection":
        if user_id in user_state:
            del user_state[user_id]

        await query.edit_message_text(
            "❌ **Cancelled Order!**\n\nOrder process has been cancelled.",
            parse_mode="Markdown",
        )

        await context.bot.send_message(
            chat_id=user_id,
            text="Please select an option from the menu below:",
            reply_markup=get_menu(user_id),
        )

    elif data == "cancel_add":
        if user_id in user_state:
            del user_state[user_id]

        await query.edit_message_text(
            "❌ **Cancelled Order!**\n\nCoupon addition has been cancelled.",
            parse_mode="Markdown",
        )

        if is_admin(user_id):
            await context.bot.send_message(
                chat_id=user_id,
                text="Admin menu:",
                reply_markup=get_admin_menu(user_id),
            )

    elif data == "cancel_delete_cat":
        await query.edit_message_text(
            "❌ **Category deletion cancelled!**", parse_mode="Markdown"
        )

        if is_admin(user_id):
            await context.bot.send_message(
                chat_id=user_id,
                text="Admin menu:",
                reply_markup=get_admin_menu(user_id),
            )

    elif data.startswith("delete_cat_"):
        if not is_admin(user_id):
            await query.answer("❌ Admin only!", show_alert=True)
            return

        # Extract service key (handle keys with underscores)
        service_key = data[len("delete_cat_") :]  # Get everything after "delete_cat_"

        if service_key not in SERVICES:
            await query.answer("❌ Category not found!", show_alert=True)
            return

        # Prevent deleting predefined categories (optional - you can remove this if you want)
        # if service_key in ["500", "1000", "2000", "4000"]:
        #     await query.answer("❌ Cannot delete predefined categories!", show_alert=True)
        #     return

        category_name = SERVICES[service_key]["name"]
        stock_count = len(SERVICES[service_key]["stock"])

        # Delete the category
        del SERVICES[service_key]
        save_data()

        await query.answer(f"✅ Category deleted!", show_alert=True)
        await query.edit_message_text(
            f"🗑️ **Category Deleted Successfully!**\n\n"
            f"📦 **Category:** `{category_name}`\n"
            f"📊 **Stock Deleted:** {stock_count} coupons\n\n"
            f"Category aur uska saara stock permanently delete ho gaya hai.",
            parse_mode="Markdown",
        )

        await context.bot.send_message(
            chat_id=user_id, text="Admin menu:", reply_markup=get_admin_menu(user_id)
        )

    elif data == "cancel_price":
        if user_id in user_state:
            del user_state[user_id]

        await query.edit_message_text(
            "❌ **Cancelled Order!**\n\nPrice change has been cancelled.",
            parse_mode="Markdown",
        )

        if is_admin(user_id):
            await context.bot.send_message(
                chat_id=user_id,
                text="Admin menu:",
                reply_markup=get_admin_menu(user_id),
            )

    elif data == "cancel_redeem":
        if user_id in user_state:
            del user_state[user_id]

        await query.edit_message_text(
            "❌ **Cancelled Order!**\n\nRedemption has been cancelled.",
            parse_mode="Markdown",
        )

        if is_admin(user_id):
            await context.bot.send_message(
                chat_id=user_id,
                text="Admin menu:",
                reply_markup=get_admin_menu(user_id),
            )

    elif data == "start_support":
        await query.edit_message_text(
            "💬 **Send your message**\n\n"
            "Aap apna question, issue ya complaint yahan likh kar bhejein.\n"
            "Admin aapko jaldi reply karega.\n\n"
            "👇 **Apna message type karein:**",
            parse_mode="Markdown",
        )

        user_state[user_id] = {"action": "sending_support"}

        await context.bot.send_message(
            chat_id=user_id,
            text="📝 **Type your message:**\n\n"
            "Aap apna message yahan type karein...",
            reply_markup=get_support_cancel_keyboard(),
            parse_mode="Markdown",
        )

    elif data.startswith("reply_support_"):
        if not is_admin(user_id):
            await query.answer("❌ Admin only!", show_alert=True)
            return

        parts = data.split("_")
        target_user_id = int(parts[2])
        ticket_id = parts[3] if len(parts) > 3 else None

        # Set state for admin to reply
        user_state[user_id] = {
            "action": "replying_support",
            "target_user_id": target_user_id,
            "ticket_id": ticket_id,
        }

        await query.answer("💬 Reply mode activated!", show_alert=True)

        # Get ticket info if available
        ticket_info = ""
        if ticket_id and ticket_id in support_tickets:
            ticket = support_tickets[ticket_id]
            ticket_info = (
                f"📝 **Original Message:**\n" f"{ticket.get('message', 'N/A')}\n\n"
            )

        await context.bot.send_message(
            chat_id=user_id,
            text=(
                f"💬 **Reply to User**\n\n"
                f"👤 **User ID:** `{target_user_id}`\n"
                f"🆔 **Ticket ID:** `{ticket_id}`\n\n"
                f"{ticket_info}"
                f"👇 **Apna reply type karein:**\n\n"
                f"Type 'cancel' to cancel."
            ),
            parse_mode="Markdown",
            reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton("❌ Cancel Reply")]], resize_keyboard=True
            ),
        )

    elif data == "close_support":
        await query.edit_message_text(
            "✅ **Support window closed.**\n\nReturning to main menu...",
            parse_mode="Markdown",
        )

        stock_display = get_stock_display()
        welcome_text = f"""
{stock_display}

Hello, **{query.from_user.first_name}!** 👋

If you want to buy coupons, select from the buttons below:
        """

        await context.bot.send_message(
            chat_id=user_id,
            text=welcome_text,
            reply_markup=get_menu(user_id),
            parse_mode="Markdown",
        )

    elif data.startswith("price_"):
        if not is_admin(user_id):
            await query.answer("❌ Admin only!", show_alert=True)
            return

        # Extract service key (handle keys with underscores)
        service_key = data[len("price_") :]  # Get everything after "price_"

        # Get current price from pricing tier if available, otherwise from base price
        current_price = SERVICES[service_key].get("price", 0)
        if "pricing" in SERVICES[service_key] and SERVICES[service_key]["pricing"]:
            current_price = SERVICES[service_key]["pricing"][0].get(
                "price", current_price
            )

        user_state[user_id] = {"action": "changing_price", "service_key": service_key}

        # Show current pricing info
        pricing_info = ""
        if "pricing" in SERVICES[service_key] and SERVICES[service_key]["pricing"]:
            pricing_info = "\n\n**Current Pricing:**\n"
            for tier in SERVICES[service_key]["pricing"]:
                if tier["min_qty"] == tier["max_qty"]:
                    pricing_info += (
                        f"• Qty {tier['min_qty']}: ₹{tier['price']} / coupon\n"
                    )
                else:
                    pricing_info += f"• Qty {tier['min_qty']}-{tier['max_qty']}: ₹{tier['price']} / coupon\n"

        await query.edit_message_text(
            f"💰 **Change Price for {SERVICES[service_key]['name']}**\n\n"
            f"**Current Price:** ₹{current_price} / coupon{pricing_info}\n\n"
            "👇 **Enter new price (in ₹):**\n\n"
            "💡 **Note:** This will update the base price for Qty 1-100.",
            parse_mode="Markdown",
        )

        # Send keyboard for cancel option
        await context.bot.send_message(
            chat_id=user_id,
            text="💡 **Tip:** Use Cancel button to cancel.",
            reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
            ),
            parse_mode="Markdown",
        )

    elif data.startswith("qty_redeem_"):
        if not is_admin(user_id):
            await query.answer("❌ Admin only!", show_alert=True)
            return

        # Extract service key and quantity (handle keys with underscores)
        # Format: qty_redeem_<service_key>_<quantity>
        # Last part is quantity, everything between "qty_redeem_" and last "_" is service_key
        try:
            # Remove "qty_redeem_" prefix
            remaining = data[len("qty_redeem_") :]
            if not remaining:
                raise ValueError("Empty data after prefix")

            # Split by "_" from right to get quantity (last part)
            # Everything before last "_" is service_key
            last_underscore = remaining.rfind("_")
            if last_underscore == -1:
                raise ValueError("No quantity found")

            service_key = remaining[:last_underscore]  # Everything before last "_"
            quantity_str = remaining[last_underscore + 1 :]  # Everything after last "_"

            if not service_key or not quantity_str:
                raise ValueError("Empty service_key or quantity")

            quantity = int(quantity_str)

            # Validate service_key exists
            if service_key not in SERVICES:
                await query.answer("❌ Service not found!", show_alert=True)
                return

            # Ensure service has stock field
            if "stock" not in SERVICES[service_key]:
                SERVICES[service_key]["stock"] = []
        except (ValueError, IndexError) as e:
            await query.answer("❌ Invalid redeem request!", show_alert=True)
            print(f"❌ Error parsing qty_redeem callback: {data}, Error: {e}")
            return

        # Ensure service has stock field
        if "stock" not in SERVICES[service_key]:
            SERVICES[service_key]["stock"] = []

        stock_list = SERVICES[service_key].get("stock", [])
        if len(stock_list) < quantity:
            await query.edit_message_text(
                f"❌ **Not enough coupons available!**\n\n"
                f"Available: {len(stock_list)}\n"
                f"Requested: {quantity}",
                parse_mode="Markdown",
            )
            return

        coupon_codes = []
        for i in range(quantity):
            if SERVICES[service_key]["stock"]:
                coupon = SERVICES[service_key]["stock"].pop(0)
                coupon_codes.append(coupon)

        coupon_text = "\n".join([f"`{code.replace('@', '')}`" for code in coupon_codes])

        await context.bot.send_message(
            chat_id=user_id,
            text=(
                f"🎁 **Coupons Redeemed Successfully!**\n\n"
                f"🎟️ **Quantity:** {quantity}\n"
                f"📦 **Service:** {SERVICES[service_key]['name']}\n\n"
                f"**Your Redeemed Coupon Codes:**\n\n"
                f"{coupon_text}\n\n"
                f"📊 **Remaining Stock:** {len(SERVICES[service_key]['stock'])}"
            ),
            parse_mode="Markdown",
        )

        await query.edit_message_text(
            f"✅ **{quantity} coupons redeemed from {SERVICES[service_key]['name']}!**\n\n"
            f"Coupons have been sent to you directly.",
            parse_mode="Markdown",
        )

        if user_id in user_state:
            del user_state[user_id]

        save_data()

    elif data.startswith("redeem_"):
        if not is_admin(user_id):
            await query.answer("❌ Admin only!", show_alert=True)
            return

        # Extract service key (handle keys with underscores)
        service_key = data[len("redeem_") :]  # Get everything after "redeem_"

        if service_key not in SERVICES:
            await query.answer("❌ Service not found!", show_alert=True)
            return

        if not SERVICES[service_key].get("stock"):
            await query.edit_message_text(
                f"❌ **{SERVICES[service_key]['name']} Out of Stock!**\n\nNo coupons available for redemption.",
                parse_mode="Markdown",
            )
            return

        stock_count = len(SERVICES[service_key]["stock"])

        # Redeem 1 coupon by default (or ask for quantity)
        await query.edit_message_text(
            f"🔄 **Redeem Coupons from {SERVICES[service_key]['name']}**\n\n"
            f"📊 **Available:** {stock_count} coupons\n\n"
            f"**How many coupons do you want to redeem?**\n"
            f"Enter quantity (1-{stock_count}):",
            parse_mode="Markdown",
        )

        # Set state for quantity input
        user_state[user_id] = {"action": "redeem_quantity", "service_key": service_key}

        # Send keyboard for cancel option
        await context.bot.send_message(
            chat_id=user_id,
            text="💡 **Tip:** Type the quantity number or use Cancel button.",
            reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton("🔙 Cancel")]], resize_keyboard=True
            ),
            parse_mode="Markdown",
        )

    elif data.startswith("add_"):
        if not is_admin(user_id):
            await query.answer("❌ Admin only!", show_alert=True)
            return

        # Extract service key (handle keys with underscores)
        service_key = data[len("add_") :]  # Get everything after "add_"
        user_state[user_id] = {"action": "adding_coupons", "service_key": service_key}

        await query.edit_message_text(
            f"📝 **Adding coupons for {SERVICES[service_key]['name']}**\n\n"
            "Send coupon codes (one per line):",
            parse_mode="Markdown",
        )

    # Admin approve/reject
    elif data.startswith("admin_approve_"):
        if not is_admin(user_id):
            await query.answer("❌ Admin only!", show_alert=True)
            return

        order_id = data.split("_")[2]

        if order_id not in orders:
            await query.answer("❌ Order not found!", show_alert=True)
            return

        order = orders[order_id]

        # Check if already processed
        if order["status"] in ["approved", "rejected"]:
            status_text = (
                "already approved"
                if order["status"] == "approved"
                else "already rejected"
            )
            await query.answer(f"❌ Order {status_text}!", show_alert=True)
            return

        service_key = order["service"]
        quantity = order["quantity"]

        # Check stock
        if len(SERVICES[service_key]["stock"]) < quantity:
            await query.answer("❌ Not enough stock!", show_alert=True)
            return

        # Get coupons
        coupon_codes = []
        for i in range(quantity):
            if SERVICES[service_key]["stock"]:
                coupon = SERVICES[service_key]["stock"].pop(0)
                coupon_codes.append(coupon)

        # Update order
        orders[order_id]["status"] = "approved"
        orders[order_id]["coupon_codes"] = coupon_codes

        # Send coupons to user
        coupon_text = "\n".join([f"`{code.replace('@', '')}`" for code in coupon_codes])

        await context.bot.send_message(
            chat_id=order["user"],
            text=(
                f"✅ **Payment Verified & Approved!**\n\n"
                f"🆔 **Order ID:** `{order_id}`\n"
                f"📦 **Service:** {order.get('service_name', service_key)}\n"
                f"🔢 **Quantity:** {quantity}\n"
                f"💰 **Amount:** ₹{order['amount']}\n\n"
                f"🎟️ **Your Coupon Codes:**\n"
                f"{coupon_text}"
            ),
            parse_mode="Markdown",
            reply_markup=get_menu(order["user"]),
        )

        # Update admin message - check if it's a photo message
        update_text = (
            f"✅ **Order Approved!**\n\n"
            f"🆔 **Order ID:** {order_id}\n"
            f"👤 **User:** {order.get('first_name', 'Unknown')}\n"
            f"💰 **Amount:** ₹{order['amount']}\n"
            f"🎟️ **Coupons Sent:** {quantity}\n\n"
            f"✅ **Status:** COMPLETED"
        )

        try:
            # Try editing as text first
            await query.edit_message_text(update_text, parse_mode="Markdown")
        except:
            try:
                # If it's a photo message, edit caption instead
                await query.edit_message_caption(
                    caption=update_text, parse_mode="Markdown"
                )
            except:
                # If both fail, send a new message
                await context.bot.send_message(
                    chat_id=user_id, text=update_text, parse_mode="Markdown"
                )

        # Remove proof
        if order_id in payment_proofs:
            del payment_proofs[order_id]

        save_data()

    elif data.startswith("admin_reject_"):
        if not is_admin(user_id):
            await query.answer("❌ Admin only!", show_alert=True)
            return

        try:
            order_id = data.split("_")[2]
        except IndexError:
            await query.answer("❌ Invalid order ID!", show_alert=True)
            return

        if order_id not in orders:
            await query.answer("❌ Order not found!", show_alert=True)
            return

        order = orders[order_id]

        # Check if already processed
        if order["status"] in ["approved", "rejected"]:
            status_text = (
                "already approved"
                if order["status"] == "approved"
                else "already rejected"
            )
            await query.answer(f"❌ Order {status_text}!", show_alert=True)
            return

        # Answer the callback first
        await query.answer("🔄 Processing rejection...")

        # Update order
        orders[order_id]["status"] = "rejected"

        # Send rejection to user
        try:
            await context.bot.send_message(
                chat_id=order["user"],
                text=(
                    f"❌ **Payment Rejected!**\n\n"
                    f"🆔 **Order ID:** `{order_id}`\n"
                    f"📦 **Service:** {order.get('service_name', 'Unknown')}\n"
                    f"💰 **Amount:** ₹{order['amount']}\n\n"
                    f"⚠️ **Reason:** Payment verification failed.\n\n"
                    f"📞 **Support:** Contact admin for appeal."
                ),
                parse_mode="Markdown",
                reply_markup=ReplyKeyboardMarkup(
                    [[KeyboardButton("📞 Support"), KeyboardButton("/start")]],
                    resize_keyboard=True,
                ),
            )
        except Exception as e:
            print(f"⚠️ Error sending rejection to user: {e}")

        # Update admin message - check if it's a photo message
        update_text = (
            f"❌ **Order Rejected!**\n\n"
            f"🆔 **Order ID:** {order_id}\n"
            f"👤 **User:** {order.get('first_name', 'Unknown')}\n"
            f"💰 **Amount:** ₹{order['amount']}\n\n"
            f"❌ **Status:** REJECTED\n"
            f"User has been notified."
        )

        try:
            # Try editing as text first
            await query.edit_message_text(update_text, parse_mode="Markdown")
        except Exception as e1:
            try:
                # If it's a photo message, edit caption instead
                await query.edit_message_caption(
                    caption=update_text, parse_mode="Markdown"
                )
            except Exception as e2:
                # If both fail, send a new message
                try:
                    await context.bot.send_message(
                        chat_id=user_id, text=update_text, parse_mode="Markdown"
                    )
                except Exception as e3:
                    print(f"⚠️ Error updating admin message: {e1}, {e2}, {e3}")

        # Remove proof
        if order_id in payment_proofs:
            del payment_proofs[order_id]

        save_data()


# ================= ULTRA-FAST COMMANDS =================
async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ultra-fast broadcast command"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("❌ Admin only command!")
        return

    if not context.args:
        await update.message.reply_text(
            "📢 **Ultra-Fast Broadcast System**\n\n"
            "Usage: `/broadcast your message here`",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(update.effective_user.id),
        )
        return

    broadcast_message = " ".join(context.args)
    user_id = update.effective_user.id

    total_users = len(all_users)
    start_time = time.time()
    user_list = list(all_users)

    chunk_size = 200
    chunks = [user_list[i : i + chunk_size] for i in range(0, total_users, chunk_size)]

    total_sent = 0
    total_failed = 0

    for chunk_num, chunk in enumerate(chunks, 1):
        tasks = []
        for uid in chunk:
            tasks.append(ultra_broadcast_send(context.bot, uid, broadcast_message))

        results = await asyncio.gather(*tasks, return_exceptions=True)

        for result in results:
            if result:
                total_sent += 1
            else:
                total_failed += 1

    total_time = time.time() - start_time
    avg_speed = total_sent / total_time if total_time > 0 else 0
    success_rate = (total_sent / total_users * 100) if total_users > 0 else 0

    report = f"""✅ **Ultra-Fast Broadcast Complete!**

⚡️ **Performance:**
• Total Users: {total_users:,}
• Time Taken: {total_time:.2f} seconds
• Speed: {avg_speed:.0f} users/second

📊 **Results:**
• ✅ Sent: {total_sent:,} users
• ❌ Failed: {total_failed:,} users
• 📈 Success Rate: {success_rate:.1f}%"""

    await update.message.reply_text(
        report, parse_mode="Markdown", reply_markup=get_admin_menu(user_id)
    )
    save_data()


async def redeem_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Redeem command"""
    user_id = update.effective_user.id

    if not is_admin(user_id):
        await update.message.reply_text("❌ Admin only command!")
        return

    redeem_kb = get_redeem_keyboard()
    if redeem_kb:
        await update.message.reply_text(
            "🔄 **Select service to redeem coupons:**", reply_markup=redeem_kb
        )
    else:
        await update.message.reply_text(
            "❌ **No coupons available for redemption!**",
            reply_markup=get_admin_menu(user_id),
        )


async def restart_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Restart bot"""
    user_id = update.effective_user.id

    if not is_admin(user_id):
        await update.message.reply_text("❌ Admin only command!")
        return

    cancelled_count = 0
    for order_id, order in list(orders.items()):
        if order["status"] == "pending_proof":
            orders[order_id]["status"] = "cancelled"
            cancelled_count += 1

    user_state.clear()
    save_data()

    await update.message.reply_text(
        f"🔄 **Bot Restarting...**\n\n"
        f"✅ **{cancelled_count}** pending orders cancelled\n"
        f"🧹 All user sessions cleared\n"
        f"⚡ Bot restarting...",
        parse_mode="Markdown",
    )

    await asyncio.sleep(2)

    import sys

    os.execv(sys.executable, ["python"] + sys.argv)


async def backup_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Manual backup command"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("❌ Admin only command!")
        return

    msg = await update.message.reply_text("🔄 Creating backup...")

    success = await send_backup_to_bot()

    if success:
        await msg.edit_text("✅ Backup created and sent successfully!")
    else:
        await msg.edit_text("❌ Backup failed!")


async def proofs_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """View pending proofs command"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("❌ Admin only command!")
        return

    proofs_text = "📋 **Pending Payment Proofs:**\n\n"
    pending_count = 0

    for order_id, proof in payment_proofs.items():
        if order_id in orders and orders[order_id]["status"] == "pending_proof":
            pending_count += 1
            order = orders[order_id]
            proofs_text += f"🆔 **Order ID:** {order_id}\n"
            proofs_text += f"👤 **User:** {proof.get('first_name', 'Unknown')}\n"
            proofs_text += f"📦 **Service:** {order.get('service_name', 'Unknown')}\n"
            proofs_text += f"🔢 **Quantity:** {order.get('quantity', 1)}\n"
            proofs_text += f"💰 **Amount:** ₹{order.get('amount', 0)}\n"
            proofs_text += f"📸 **Proof Type:** {proof.get('type', 'Unknown')}\n"

            if proof.get("type") == "utr":
                proofs_text += f"🔢 **UTR:** `{proof.get('utr', 'N/A')}`\n"

            proofs_text += f"🕒 **Received:** {proof.get('timestamp', 'N/A')}\n"

            # Add approve/reject buttons
            proofs_text += f"[Approve](https://t.me/{context.bot.username}?start=approve_{order_id}) | "
            proofs_text += f"[Reject](https://t.me/{context.bot.username}?start=reject_{order_id})\n"

            proofs_text += f"─────────────────\n"

    if pending_count == 0:
        proofs_text = "✅ **No pending payment proofs!**"

    await update.message.reply_text(
        proofs_text,
        parse_mode="Markdown",
        reply_markup=get_admin_menu(update.effective_user.id),
    )


async def reply_ticket_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reply to ticket by ticket number command"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("❌ Admin only command!")
        return

    if not context.args:
        await update.message.reply_text(
            "💬 **Reply to Support Ticket**\n\n"
            "**Usage:** `/reply_ticket TKT-12345678`\n\n"
            "Ya menu se '💬 Reply to Ticket' button use karein.",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(update.effective_user.id),
        )
        return

    user_id = update.effective_user.id
    ticket_id_raw = " ".join(context.args).strip().upper()

    # Clean ticket ID
    if ticket_id_raw.startswith("TKT-"):
        ticket_id = ticket_id_raw
    elif ticket_id_raw.startswith("TKT"):
        ticket_id = f"TKT-{ticket_id_raw[3:]}"
    else:
        ticket_id = f"TKT-{ticket_id_raw}"

    # Check if ticket exists
    if ticket_id not in support_tickets:
        await update.message.reply_text(
            f"❌ **Ticket not found!**\n\n"
            f"Ticket `{ticket_id}` exist nahi karta.\n\n"
            f"Please check ticket number.",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(user_id),
        )
        return

    ticket = support_tickets[ticket_id]

    # Set state for replying
    user_state[user_id] = {
        "action": "replying_support",
        "target_user_id": ticket["user_id"],
        "ticket_id": ticket_id,
    }

    # Show ticket details
    ticket_info = (
        f"💬 **Reply to Ticket**\n\n"
        f"🎫 **Ticket Number:** `{ticket_id}`\n"
        f"👤 **User:** {ticket.get('user_name', 'Unknown')}\n"
        f"🆔 **User ID:** `{ticket['user_id']}`\n"
        f"📝 **Original Message:**\n{ticket.get('message', 'N/A')}\n\n"
        f"🕒 **Created:** {datetime.fromisoformat(ticket['timestamp']).strftime('%I:%M %p, %d %b')}\n\n"
        f"👇 **Apna reply type karein:**"
    )

    await update.message.reply_text(
        ticket_info,
        parse_mode="Markdown",
        reply_markup=ReplyKeyboardMarkup(
            [[KeyboardButton("❌ Cancel Reply")]], resize_keyboard=True
        ),
    )


async def block_user_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Block user by chat ID command"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("❌ Admin only command!")
        return

    if not context.args:
        await update.message.reply_text(
            "🚫 **Block User**\n\n"
            "**Usage:** `/block_user 123456789`\n\n"
            "Ya menu se '🚫 Block User' button use karein.",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(update.effective_user.id),
        )
        return

    user_id = update.effective_user.id
    try:
        target_user_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ **Invalid Chat ID!**\n\n" "Please enter a valid number (Chat ID).",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(user_id),
        )
        return

    # Check if trying to block admin
    if target_user_id in ADMIN_IDS:
        await update.message.reply_text(
            "❌ **Cannot block admin!**\n\n" "Admins ko block nahi kar sakte.",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(user_id),
        )
        return

    # Block user
    blocked_users.add(target_user_id)

    # Notify user (if possible)
    try:
        await context.bot.send_message(
            chat_id=target_user_id,
            text=(
                "❌ **You have been blocked!**\n\n"
                "Aap ko bot use karne ki permission nahi hai.\n"
                "Contact admin for more information."
            ),
            parse_mode="Markdown",
        )
    except:
        pass

    # Confirm to admin
    await update.message.reply_text(
        f"✅ **User Blocked Successfully!**\n\n"
        f"🆔 **Chat ID:** `{target_user_id}`\n\n"
        f"User ko ab bot use karne ki permission nahi hai.",
        parse_mode="Markdown",
        reply_markup=get_admin_menu(user_id),
    )

    save_data()


async def unblock_user_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Unblock user by chat ID command"""
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("❌ Admin only command!")
        return

    if not context.args:
        await update.message.reply_text(
            "✅ **Unblock User**\n\n" "**Usage:** `/unblock_user 123456789`",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(update.effective_user.id),
        )
        return

    user_id = update.effective_user.id
    try:
        target_user_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text(
            "❌ **Invalid Chat ID!**\n\n" "Please enter a valid number (Chat ID).",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(user_id),
        )
        return

    # Unblock user
    if target_user_id in blocked_users:
        blocked_users.remove(target_user_id)

        # Notify user (if possible)
        try:
            await context.bot.send_message(
                chat_id=target_user_id,
                text=(
                    "✅ **You have been unblocked!**\n\n"
                    "Ab aap bot use kar sakte hain."
                ),
                parse_mode="Markdown",
            )
        except:
            pass

        await update.message.reply_text(
            f"✅ **User Unblocked Successfully!**\n\n"
            f"🆔 **Chat ID:** `{target_user_id}`\n\n"
            f"User ab bot use kar sakta hai.",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(user_id),
        )
    else:
        await update.message.reply_text(
            f"⚠️ **User not blocked!**\n\n"
            f"Chat ID `{target_user_id}` already unblocked hai.",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(user_id),
        )

    save_data()


async def send_startup_notification(context: ContextTypes.DEFAULT_TYPE):
    """Send startup notification to all admins"""
    try:
        stock_display = get_stock_display_for_status()
        timestamp = datetime.now().strftime("%d-%b-%Y %I:%M %p")

        startup_msg = (
            f"🚀 **Bot Started Successfully!**\n\n"
            f"📅 **Startup Time:** {timestamp}\n"
            f"📊 **Status:** {bot_status}\n\n"
            f"{stock_display}\n"
            f"✅ Bot is now active and ready to handle requests.\n\n"
            f"Total Users: {len(all_users)}\n"
            f"Total Orders: {len(orders)}\n"
            f"Support Tickets: {len(support_tickets)}\n"
            f"Blocked Users: {len(blocked_users)}"
        )

        # Send to all admins
        for admin_id in ADMIN_IDS:
            try:
                await context.bot.send_message(
                    chat_id=admin_id, text=startup_msg, parse_mode="Markdown"
                )
            except Exception as e:
                print(f"⚠️ Failed to send startup notification to admin {admin_id}: {e}")

        print("✅ Startup notifications sent to all admins")
    except Exception as e:
        print(f"❌ Error sending startup notification: {e}")


async def save_report_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Save stock report as TXT file (all bots data for super admin)"""
    if (
        not is_admin(update.effective_user.id)
        or update.effective_user.id != SUPER_ADMIN_ID
    ):
        await update.message.reply_text("❌ Super Admin only command!")
        return

    user_id = update.effective_user.id

    try:
        # Load all bots config
        load_bots_config()

        # Aggregate data from all bots
        all_sold_by_service = {}  # {bot_name: {service: [codes]}}
        all_stock_by_service = {}  # {bot_name: {service: [codes]}}
        all_services = set()

        # Process current bot data
        current_bot_name = SHOP_NAME
        sold_by_service = {}
        for order_id, order in orders.items():
            if order.get("status") == "approved" and order.get("coupon_codes"):
                service_name = order.get("service_name", "Unknown")
                if service_name not in sold_by_service:
                    sold_by_service[service_name] = []
                sold_by_service[service_name].extend(order["coupon_codes"])
                all_services.add(service_name)

        stock_by_service = {}
        for key, service in SERVICES.items():
            service_name = service["name"]
            stock_by_service[service_name] = service["stock"]
            all_services.add(service_name)

        all_sold_by_service[current_bot_name] = sold_by_service
        all_stock_by_service[current_bot_name] = stock_by_service

        # Process other bots' data
        for bot_id, bot_config in BOTS_CONFIG.items():
            if bot_config.get("token") == BOT_TOKEN:
                continue  # Skip current bot

            bot_data_file = bot_config.get("data_file")
            if not bot_data_file:
                continue

            bot_data = load_bot_data_from_file(bot_data_file)
            if not bot_data:
                continue

            bot_name = bot_config.get("shop_name", bot_id)
            bot_orders = bot_data.get("orders", {})
            bot_services = bot_data.get("services", {})

            bot_sold_by_service = {}
            for order_id, order in bot_orders.items():
                if order.get("status") == "approved" and order.get("coupon_codes"):
                    service_name = order.get("service_name", "Unknown")
                    if service_name not in bot_sold_by_service:
                        bot_sold_by_service[service_name] = []
                    bot_sold_by_service[service_name].extend(order["coupon_codes"])
                    all_services.add(service_name)

            bot_stock_by_service = {}
            for key, service in bot_services.items():
                service_name = service.get("name", key)
                bot_stock_by_service[service_name] = service.get("stock", [])
                all_services.add(service_name)

            all_sold_by_service[bot_name] = bot_sold_by_service
            all_stock_by_service[bot_name] = bot_stock_by_service

        # Build report content for file
        timestamp = datetime.now().strftime("%d-%b-%Y %I:%M %p")
        report_lines = []
        report_lines.append("=" * 60)
        report_lines.append("ALL BOTS STOCK REPORT")
        report_lines.append(f"Generated on: {timestamp}")
        report_lines.append("=" * 60)
        report_lines.append("")

        # Sort services: numeric first (descending), then alphabetical
        def sort_key(service_name):
            import re

            match = re.match(r"(\d+)", service_name)
            if match:
                return (-int(match.group(1)), service_name.lower())
            return (1, service_name.lower())

        sorted_services = sorted(all_services, key=sort_key)

        # Show stock per bot
        for bot_name in sorted(all_stock_by_service.keys()):
            bot_stock = all_stock_by_service[bot_name]
            report_lines.append(f"BOT: {bot_name}")
            report_lines.append("=" * 60)
            report_lines.append("")

            for service_name in sorted_services:
                codes = bot_stock.get(service_name, [])
                report_lines.append(f"{service_name} ({len(codes)} available)")
                report_lines.append("-" * 40)

                if codes:
                    for coupon in codes:
                        report_lines.append(f"  {coupon}")
                else:
                    report_lines.append("  (Out of Stock)")
                report_lines.append("")

        # Add sold coupons section (aggregated)
        report_lines.append("=" * 60)
        report_lines.append("Sell huye (All Bots Combined):")
        report_lines.append("=" * 60)
        report_lines.append("")

        total_sold = 0
        for service_name in sorted_services:
            service_sold = []
            for bot_name in all_sold_by_service:
                service_sold.extend(all_sold_by_service[bot_name].get(service_name, []))

            if service_sold:
                report_lines.append(f"{service_name}: ({len(service_sold)} total)")
                for code in service_sold:
                    report_lines.append(f"  {code}")
                report_lines.append("")
                total_sold += len(service_sold)

        if total_sold == 0:
            report_lines.append("  (No coupons sold yet)")

        report_lines.append("")
        report_lines.append("=" * 60)
        report_lines.append(f"Total Sold (All Bots): {total_sold}")
        report_lines.append("=" * 60)

        report_content = "\n".join(report_lines)

        # Save to file
        filename = f"Stock_Report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        with open(filename, "w", encoding="utf-8") as f:
            f.write(report_content)

        # Send file
        await context.bot.send_document(
            chat_id=user_id,
            document=open(filename, "rb"),
            caption=f"📋 **All Bots Stock Report**\n📅 {timestamp}",
            parse_mode="Markdown",
        )

        # Clean up file
        try:
            os.remove(filename)
        except:
            pass

        await update.message.reply_text(
            "✅ **Report saved and sent!**", reply_markup=get_admin_menu(user_id)
        )

    except Exception as e:
        await update.message.reply_text(
            f"❌ **Error saving report:** {e}", reply_markup=get_admin_menu(user_id)
        )


# ================= BOT MANAGEMENT COMMANDS =================
async def bot_off_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Turn off a bot by bot_id"""
    if (
        not is_admin(update.effective_user.id)
        or update.effective_user.id != SUPER_ADMIN_ID
    ):
        await update.message.reply_text("❌ Super Admin only command!")
        return

    if not context.args:
        await update.message.reply_text(
            "🔴 **Bot OFF**\n\n"
            "**Usage:** `/bot_off <bot_id>`\n\n"
            "**Example:** `/bot_off bot_12345678`",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(update.effective_user.id),
        )
        return

    bot_id = context.args[0]
    load_bots_config()

    if bot_id not in BOTS_CONFIG:
        await update.message.reply_text(
            f"❌ **Bot not found!**\n\nBot ID `{bot_id}` exist nahi karta.",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(update.effective_user.id),
        )
        return

    BOTS_CONFIG[bot_id]["status"] = "OFF"
    save_bots_config()

    await update.message.reply_text(
        f"🔴 **Bot Turned OFF!**\n\n🆔 **Bot ID:** `{bot_id}`\n📦 **Shop:** `{BOTS_CONFIG[bot_id].get('shop_name', 'N/A')}`",
        parse_mode="Markdown",
        reply_markup=get_admin_menu(update.effective_user.id),
    )


async def bot_on_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Turn on a bot by bot_id"""
    if (
        not is_admin(update.effective_user.id)
        or update.effective_user.id != SUPER_ADMIN_ID
    ):
        await update.message.reply_text("❌ Super Admin only command!")
        return

    if not context.args:
        await update.message.reply_text(
            "🟢 **Bot ON**\n\n**Usage:** `/bot_on <bot_id>`\n\n**Example:** `/bot_on bot_12345678`",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(update.effective_user.id),
        )
        return

    bot_id = context.args[0]
    load_bots_config()

    if bot_id not in BOTS_CONFIG:
        await update.message.reply_text(
            f"❌ **Bot not found!**\n\nBot ID `{bot_id}` exist nahi karta.",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(update.effective_user.id),
        )
        return

    BOTS_CONFIG[bot_id]["status"] = "ON"
    save_bots_config()

    await update.message.reply_text(
        f"🟢 **Bot Turned ON!**\n\n🆔 **Bot ID:** `{bot_id}`\n📦 **Shop:** `{BOTS_CONFIG[bot_id].get('shop_name', 'N/A')}`",
        parse_mode="Markdown",
        reply_markup=get_admin_menu(update.effective_user.id),
    )


async def bot_delete_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Delete a bot by bot_id"""
    if (
        not is_admin(update.effective_user.id)
        or update.effective_user.id != SUPER_ADMIN_ID
    ):
        await update.message.reply_text("❌ Super Admin only command!")
        return

    if not context.args:
        await update.message.reply_text(
            "🗑️ **Delete Bot**\n\n**Usage:** `/bot_delete <bot_id>`\n\n⚠️ **Warning:** Permanent action!",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(update.effective_user.id),
        )
        return

    bot_id = context.args[0]
    load_bots_config()

    if bot_id not in BOTS_CONFIG:
        await update.message.reply_text(
            f"❌ **Bot not found!**\n\nBot ID `{bot_id}` exist nahi karta.",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(update.effective_user.id),
        )
        return

    if bot_id == "main_bot":
        await update.message.reply_text(
            "❌ **Cannot delete main bot!**",
            parse_mode="Markdown",
            reply_markup=get_admin_menu(update.effective_user.id),
        )
        return

    bot_name = BOTS_CONFIG[bot_id].get("shop_name", bot_id)
    del BOTS_CONFIG[bot_id]
    save_bots_config()

    await update.message.reply_text(
        f"🗑️ **Bot Deleted!**\n\n🆔 **Bot ID:** `{bot_id}`\n📦 **Shop:** `{bot_name}`",
        parse_mode="Markdown",
        reply_markup=get_admin_menu(update.effective_user.id),
    )


async def export_coupons_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Export all coupons from all bots"""
    user_id = update.effective_user.id
    if user_id != SUPER_ADMIN_ID:
        await update.message.reply_text("❌ Super Admin only command!")
        return

    await update.message.reply_text("⏳ **Exporting coupons from all bots...**")

    try:
        # Load latest config
        load_bots_config()

        # Prepare content
        timestamp = datetime.now().strftime("%d-%b-%Y %I:%M %p")
        export_lines = []
        export_lines.append("=" * 60)
        export_lines.append("ALL BOTS COUPON EXPORT")
        export_lines.append(f"Generated on: {timestamp}")
        export_lines.append("=" * 60)
        export_lines.append("")

        total_bots = 0
        total_coupons = 0

        # Iterate over all bots
        for bot_id, bot_config in BOTS_CONFIG.items():
            if (
                bot_config.get("status") == "OFF"
                and bot_id != "bot_" + hashlib.md5(BOT_TOKEN.encode()).hexdigest()[:12]
            ):
                # Optional: Decide if we want to skip OFF bots, but usually super admin wants ALL data
                pass

            bot_name = bot_config.get("shop_name", bot_id)
            bot_data_file = bot_config.get("data_file")

            # If it's the current bot, use global variables to get latest in-memory data
            # But better to load from file to be consistent if save_data is called
            # Let's save current data first to ensure file is up to date
            if bot_config.get("token") == BOT_TOKEN:
                save_data()

            if not bot_data_file or not os.path.exists(bot_data_file):
                export_lines.append(f"⚠️ BOT: {bot_name} (ID: {bot_id})")
                export_lines.append(f"❌ Data file not found: {bot_data_file}")
                export_lines.append("-" * 60)
                export_lines.append("")
                continue

            bot_data = load_bot_data_from_file(bot_data_file)
            if not bot_data:
                continue

            total_bots += 1
            export_lines.append(f"🤖 BOT: {bot_name} (ID: {bot_id})")
            export_lines.append("=" * 40)

            services = bot_data.get("services", {})
            has_coupons = False

            for key, service in services.items():
                stock = service.get("stock", [])
                if stock:
                    has_coupons = True
                    export_lines.append(f"📦 Service: {service.get('name', key)}")
                    export_lines.append(f"   Stock: {len(stock)}")
                    export_lines.append("-" * 20)
                    for coupon in stock:
                        export_lines.append(f"   {coupon}")
                        total_coupons += 1
                    export_lines.append("")

            if not has_coupons:
                export_lines.append("   (No coupons in stock)")

            export_lines.append("")
            export_lines.append("=" * 60)
            export_lines.append("")

        export_lines.append(f"Total Bots Scanned: {total_bots}")
        export_lines.append(f"Total Coupons Found: {total_coupons}")

        export_content = "\n".join(export_lines)

    except Exception as e:
        await update.message.reply_text(f"❌ **Export failed:** {e}")


async def send_long_message(context, chat_id, text):
    """Send long text as multiple messages"""
    max_length = 4000  # Leave some buffer
    if len(text) <= max_length:
        await context.bot.send_message(chat_id=chat_id, text=text)
        return

    # Split by lines to avoid breaking words
    lines = text.split("\n")
    current_chunk = ""

    for line in lines:
        if len(current_chunk) + len(line) + 1 > max_length:
            await context.bot.send_message(chat_id=chat_id, text=current_chunk)
            current_chunk = ""
        current_chunk += line + "\n"

    if current_chunk:
        await context.bot.send_message(chat_id=chat_id, text=current_chunk)


async def export_coupons_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Export all coupons from all bots users"""
    user_id = update.effective_user.id
    if user_id != SUPER_ADMIN_ID:
        await update.message.reply_text("❌ Super Admin only command!")
        return

    await update.message.reply_text("⏳ **Fetching all coupons...**")

    try:
        load_bots_config()
        timestamp = datetime.now().strftime("%d-%b-%Y %I:%M %p")

        total_bots = 0
        total_coupons = 0

        # We will send message bot by bot to avoid huge string manipulation
        await context.bot.send_message(
            chat_id=user_id,
            text=f"📋 **ALL BOTS COUPON REPORT**\n📅 {timestamp}\n\n========================================",
        )

        for bot_id, bot_config in BOTS_CONFIG.items():
            bot_name = bot_config.get("shop_name", bot_id)
            bot_data_file = bot_config.get("data_file")

            if bot_config.get("token") == BOT_TOKEN:
                save_data()

            if not bot_data_file or not os.path.exists(bot_data_file):
                continue

            bot_data = load_bot_data_from_file(bot_data_file)
            if not bot_data:
                continue

            total_bots += 1
            services = bot_data.get("services", {})
            has_coupons = False
            bot_report = ""

            for key, service in services.items():
                stock = service.get("stock", [])
                if stock:
                    has_coupons = True
                    bot_report += (
                        f"\n📦 {service.get('name', key)} (Stock: {len(stock)})\n"
                    )
                    bot_report += f"Replaced by: {', '.join(stock)}\n"
                    # Note: Original code listed them line by line. Combining them might save space but line-by-line is clearer.
                    # Let's stick to simple list for readability as requested "dikha do"
                    for coupon in stock:
                        pass  # The join above handles it, or we can list

            # Re-building bot report to be detailed
            bot_text = f"🤖 **BOT: {bot_name}**"

            if not has_coupons:
                # Skip empty bots to reduce spam if user wants to see CODES
                continue

            bot_text += "\n" + "=" * 20 + "\n"
            for key, service in services.items():
                stock = service.get("stock", [])
                if stock:
                    bot_text += f"📦 {service.get('name', key)}: {len(stock)}\n"
                    for coupon in stock:
                        bot_text += f"   • {coupon}\n"
                        total_coupons += 1
            bot_text += "\n"

            await send_long_message(context, user_id, bot_text)

        await context.bot.send_message(
            chat_id=user_id,
            text=f"========================================\n✅ **Done!**\n🤖 Bots Scanned: {total_bots}\n🎟️ Total Coupons: {total_coupons}",
        )

    except Exception as e:
        await update.message.reply_text(f"❌ **Export failed:** {e}")


async def sold_coupons_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """View sold coupons history (User <-> Coupon mapping)"""
    user_id = update.effective_user.id

    # Check permission
    is_super = user_id == SUPER_ADMIN_ID
    is_admin_user = is_admin(user_id)

    if not is_admin_user:
        return  # Ignore non-admins

    await update.message.reply_text("⏳ **Generating Sold Coupons Report...**")

    try:
        # Load latest config
        load_bots_config()

        timestamp = datetime.now().strftime("%d-%b-%Y %I:%M %p")
        report_lines = []
        report_lines.append("=" * 60)
        report_lines.append("SOLD COUPONS REPORT")
        report_lines.append(f"Generated on: {timestamp}")
        report_lines.append(
            f"Requested by: {update.effective_user.first_name} (ID: {user_id})"
        )
        report_lines.append("=" * 60)
        report_lines.append("")

        # Determine which bots to check
        bots_to_check = []
        if is_super:
            # Super admin sees ALL bots
            bots_to_check = list(BOTS_CONFIG.items())
        else:
            # Regular admin sees ONLY their bot(s)
            # Find which bot this admin belongs to
            for bid, bconf in BOTS_CONFIG.items():
                if user_id in bconf.get("admin_ids", []):
                    bots_to_check.append((bid, bconf))

        if not bots_to_check:
            # Should not happen if is_admin check passed, but just in case
            # Fallback to current bot if not found in any config
            current_bot_id = "current_bot"
            bots_to_check = [
                (current_bot_id, {"shop_name": SHOP_NAME, "data_file": DATA_FILE})
            ]

        total_sold = 0

        for bot_id, bot_config in bots_to_check:
            bot_name = bot_config.get("shop_name", bot_id)
            bot_data_file = bot_config.get("data_file")

            # Sync current memory if checking current bot
            if bot_config.get("token") == BOT_TOKEN:
                save_data()
                bot_orders = orders  # Use memory directly for current bot
            else:
                if not bot_data_file or not os.path.exists(bot_data_file):
                    report_lines.append(f"⚠️ BOT: {bot_name}")
                    report_lines.append(f"❌ Data file missing: {bot_data_file}")
                    report_lines.append("")
                    continue

                bot_data = load_bot_data_from_file(bot_data_file)
                if not bot_data:
                    continue
                bot_orders = bot_data.get("orders", {})

            # Filter approved orders
            approved_orders = [
                (oid, o)
                for oid, o in bot_orders.items()
                if o.get("status") == "approved" and o.get("coupon_codes")
            ]

            if not approved_orders and is_super:
                continue  # Skip empty bots for super admin to reduce clutter

            report_lines.append(f"🤖 BOT: {bot_name} (ID: {bot_id})")
            report_lines.append("-" * 40)

            if not approved_orders:
                report_lines.append("   (No sales yet)")
                report_lines.append("")
                continue

            # Sort by date/time (newest first)
            # Order ID often correlates with time, so sorting by Order ID desc is a good proxy
            approved_orders.sort(key=lambda x: x[0], reverse=True)

            for order_id, order in approved_orders:
                total_sold += len(order.get("coupon_codes", []))

                report_lines.append(
                    f"📅 Date: {order.get('date', 'N/A')} | 🕒 Time: {order.get('time', 'N/A')}"
                )
                report_lines.append(
                    f"📝 Order: {order_id} | 📦 Service: {order.get('service_name', 'Unknown')}"
                )
                report_lines.append(
                    f"👤 User: {order.get('first_name', 'Unknown')} (@{order.get('username', 'N/A')}) (ID: {order.get('user', 'N/A')})"
                )
                report_lines.append(f"💰 Amount: ₹{order.get('amount', 0)}")
                report_lines.append("🎟️ Coupons:")
                for code in order.get("coupon_codes", []):
                    report_lines.append(f"   • {code.replace('@', '')}")
                report_lines.append("-" * 30)

            report_lines.append("")
            report_lines.append("=" * 60)
            report_lines.append("")

        report_lines.append(f"Total Coupons Sold: {total_sold}")

        # report_content = "\n".join(report_lines)

        # Send as text messages
        full_report = "\n".join(report_lines)
        await send_long_message(context, user_id, full_report)

        # Send as text messages
        full_report = "\n".join(report_lines)
        await send_long_message(context, user_id, full_report)

    except Exception as e:
        await update.message.reply_text(f"❌ **Error generating report:** {e}")


async def restore_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Restore data from backup zip file"""
    user_id = update.effective_user.id
    if user_id != SUPER_ADMIN_ID:
        return

    # Check if this command is a result of a file upload
    if not update.message.document:
        await update.message.reply_text(
            "⚠️ **Restore Mode**\n\n"
            "Please reply to this message with your **Backup ZIP file** to restore data.\n"
            "Caption the file `/restore` or just upload it now."
        )
        return

    doc = update.message.document
    if not doc.file_name.endswith(".zip"):
        await update.message.reply_text(
            "❌ **Invalid file!** Please upload a .zip file."
        )
        return

    file = await doc.get_file()
    zip_path = "restore_temp.zip"
    await file.download_to_drive(zip_path)

    try:
        with zipfile.ZipFile(zip_path, "r") as zip_ref:
            # List of allowed files to extract
            file_names = zip_ref.namelist()
            restored_files = []

            for file_name in file_names:
                # Security check: only extract JSON files we expect
                if (
                    file_name == "bots_config.json"
                    or file_name == "bot_data.json"
                    or (
                        file_name.startswith("bot_data_")
                        and file_name.endswith(".json")
                    )
                ):

                    zip_ref.extract(file_name, ".")
                    restored_files.append(file_name)

        # Reload configs
        load_bots_config()
        load_data()

        await update.message.reply_text(
            "✅ **Restore Successful!**\n\n"
            f"Restored {len(restored_files)} files:\n"
            + "\n".join([f"- `{f}`" for f in restored_files])
            + "\n\n"
            "⚠️ **RESTART RECOMMENDED** to apply all changes."
        )

    except Exception as e:
        await update.message.reply_text(f"❌ **Restore Failed:** {str(e)}")
    finally:
        if os.path.exists(zip_path):
            os.remove(zip_path)


# ================= ULTRA-FAST MAIN =================
def main():
    """Ultra-fast bot main function"""
    load_bots_config()  # Load master bots configuration FIRST (auto-registers current bot)
    load_data()  # Load bot data after config is loaded

    # Clear webhook to ensure only polling is used (prevents multiple instance conflicts)
    print("🔄 Clearing webhook to prevent conflicts...")
    max_retries = 5
    for attempt in range(max_retries):
        try:
            webhook_url = f"https://api.telegram.org/bot{BOT_TOKEN}/deleteWebhook"
            # Delete webhook with drop_pending_updates
            response = requests.post(
                webhook_url, json={"drop_pending_updates": True}, timeout=15
            )
            if response.status_code == 200:
                result = response.json()
                if result.get("ok"):
                    print("✅ Webhook cleared successfully")
                    break
                else:
                    print(
                        f"⚠️ Webhook clear attempt {attempt + 1}: {result.get('description', 'Unknown error')}"
                    )

            # Wait before retry
            if attempt < max_retries - 1:
                time.sleep(2)
        except Exception as e:
            print(f"⚠️ Webhook clear attempt {attempt + 1} error: {e}")
            if attempt < max_retries - 1:
                time.sleep(2)

    # Wait to ensure webhook is fully cleared
    time.sleep(3)

    # Final check - get webhook info
    try:
        info_url = f"https://api.telegram.org/bot{BOT_TOKEN}/getWebhookInfo"
        info_response = requests.get(info_url, timeout=10)
        if info_response.status_code == 200:
            info_result = info_response.json()
            if info_result.get("ok"):
                webhook_info = info_result.get("result", {})
                if webhook_info.get("url"):
                    print(f"⚠️ WARNING: Webhook still exists: {webhook_info.get('url')}")
                    print(
                        "⚠️ This may cause conflicts. Please check if another instance is running."
                    )
                else:
                    print("✅ Confirmed: No webhook active - Polling mode ready")
    except Exception as e:
        print(f"⚠️ Could not verify webhook status: {e}")

    app = Application.builder().token(BOT_TOKEN).build()

    # Add job queue for auto backup
    app.job_queue.run_repeating(auto_backup_task, interval=300, first=300)  # 5 minutes

    # Send startup notification to all admins after 3 seconds
    app.job_queue.run_once(send_startup_notification, when=3)  # 3 seconds delay

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("broadcast", broadcast_command))
    app.add_handler(CommandHandler("redeem", redeem_command))
    app.add_handler(CommandHandler("restart", restart_command))
    app.add_handler(CommandHandler("backup", backup_command))
    app.add_handler(CommandHandler("proofs", proofs_command))
    app.add_handler(CommandHandler("reply_ticket", reply_ticket_command))
    app.add_handler(CommandHandler("block_user", block_user_command))
    app.add_handler(CommandHandler("unblock_user", unblock_user_command))
    app.add_handler(CommandHandler("save_report", save_report_command))
    app.add_handler(CommandHandler("bot_off", bot_off_command))
    app.add_handler(CommandHandler("bot_on", bot_on_command))
    app.add_handler(CommandHandler("bot_delete", bot_delete_command))
    app.add_handler(CommandHandler("export_coupons", export_coupons_command))
    app.add_handler(CommandHandler("sold_coupons", sold_coupons_command))
    app.add_handler(CommandHandler("restore", restore_command))
    # Handle documents for restore if caption is /restore
    app.add_handler(
        MessageHandler(
            filters.Document.ZIP & filters.CaptionRegex(r"^/restore"), restore_command
        )
    )

    app.add_handler(CallbackQueryHandler(handle_callback_query))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_messages))
    app.add_handler(MessageHandler(filters.PHOTO & ~filters.COMMAND, handle_messages))

    print("=" * 70)
    print("⚡ ULTRA-FAST SHEIN COUPON BOT STARTED")
    print("=" * 70)
    print(f"✅ Token: {BOT_TOKEN[:10]}...")
    print(f"✅ Response Time: < 0.1 seconds")
    print(f"✅ Broadcast Speed: 200 users/chunk")
    print(f"✅ Support: {SUPPORT_USERNAME}")
    print(f"✅ Admins: {ADMIN_IDS}")
    print(f"✅ UPI ID: {UPI_ID}")
    print(f"✅ Auto Backup: Active (every 5 minutes)")
    print(f"✅ Payment Proof System: ACTIVE")
    print(f"✅ Admin Approve/Reject: ACTIVE")
    print("=" * 70)
    print("🚀 Bot is running at MAXIMUM SPEED!")

    try:
        # Use drop_pending_updates to avoid conflicts
        app.run_polling(
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=True,
            close_loop=False,  # Prevent loop closure issues
        )
    except Exception as e:
        error_msg = str(e)
        if "Conflict" in error_msg or "terminated by other getUpdates" in error_msg:
            print("=" * 70)
            print("⚠️ CONFLICT ERROR DETECTED!")
            print("=" * 70)
            print("❌ Another bot instance is using the same token!")
            print("🔍 Possible causes:")
            print("   1. Multiple Railway services using same BOT_TOKEN")
            print("   2. Webhook still active from previous deployment")
            print("   3. Another process running with same token")
            print("")
            print("🔧 Solutions:")
            print("   1. Check Railway - ensure only ONE service per token")
            print("   2. Wait 30 seconds and restart")
            print(
                "   3. Clear webhook manually: https://api.telegram.org/bot<TOKEN>/deleteWebhook"
            )
            print("=" * 70)
            print("⏳ Waiting 30 seconds before retry...")
            time.sleep(30)
            print("🔄 Retrying...")
            main()
        else:
            print(f"❌ Bot error: {e}")
            print("🔄 Restarting in 5 seconds...")
            time.sleep(5)
            main()


if __name__ == "__main__":
    main()
