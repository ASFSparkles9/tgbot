import logging
import os
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, ContextTypes, MessageHandler, filters
from datetime import datetime, timedelta
import json
import asyncio
import time

# Настройка логирования
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# Загрузка конфигурации
try:
    from config import ADMIN_IDS, USERS_FILE
except ImportError:
    ADMIN_IDS = []
    USERS_FILE = 'users.json'

# Настройки интеграции со скриптом OpenVPN
OPENVPN_INSTALL_PATH = os.getenv('OPENVPN_INSTALL_PATH', os.path.abspath('openvpn-install.sh'))
OPENVPN_USE_SUDO = os.getenv('OPENVPN_USE_SUDO', '0') in ('1', 'true', 'yes', 'y')

# Тарифы подписок
SUBSCRIPTION_PLANS = {
    'basic': {'name': 'Базовый', 'days': 30, 'price': 500, 'max_keys': 3},
    'premium': {'name': 'Premium', 'days': 30, 'price': 1000, 'max_keys': 5},
    'vip': {'name': 'VIP', 'days': 30, 'price': 2000, 'max_keys': 10},
}


class VPNBot:
    def __init__(self, users_file=None):
        self.users_file = users_file or USERS_FILE
        self.load_users()
        self._cooldowns = {}
    
    def load_users(self):
        """Загрузка списка пользователей из файла"""
        if os.path.exists(self.users_file):
            try:
                with open(self.users_file, 'r', encoding='utf-8') as f:
                    self.users = json.load(f)
            except Exception as e:
                logger.warning(f"Не удалось прочитать {self.users_file}: {e}. Файл будет пересоздан.")
                self.users = {}
                self.save_users()
        else:
            self.users = {}
            self.save_users()
    
    def save_users(self):
        """Сохранение списка пользователей в файл"""
        with open(self.users_file, 'w', encoding='utf-8') as f:
            json.dump(self.users, f, ensure_ascii=False, indent=2)
    
    def is_admin(self, user_id: int) -> bool:
        """Проверка, является ли пользователь администратором"""
        return user_id in ADMIN_IDS or len(ADMIN_IDS) == 0
    
    def ensure_user_record(self, user_id: int, username: str = None, name: str = None) -> dict:
        """Создание/получение записи пользователя"""
        user_id_str = str(user_id)
        if user_id_str not in self.users:
            self.users[user_id_str] = {
                'username': username,
                'name': name,
                'added_at': datetime.now().isoformat(),
                'active': False,
                'subscription': None,
                'keys': [],
            }
            self.save_users()
        return self.users[user_id_str]
    
    def get_user_record(self, user_id: int) -> dict:
        """Получение записи пользователя"""
        return self.users.get(str(user_id))
    
    def add_user(self, user_id: int, username: str = None, name: str = None):
        """Добавление пользователя в список разрешенных"""
        rec = self.ensure_user_record(user_id, username, name)
        rec['active'] = True
        self.save_users()
        logger.info(f"Пользователь {user_id} добавлен в список разрешенных")
    
    def remove_user(self, user_id: int):
        """Удаление пользователя из списка разрешенных"""
        if str(user_id) in self.users:
            del self.users[str(user_id)]
            self.save_users()
            logger.info(f"Пользователь {user_id} удален")
            return True
        return False
    
    def toggle_user(self, user_id: int):
        """Переключение статуса активности пользователя"""
        user_id_str = str(user_id)
        if user_id_str in self.users:
            self.users[user_id_str]['active'] = not self.users[user_id_str].get('active', True)
            self.save_users()
            return self.users[user_id_str]['active']
        return None
    
    def is_user_allowed(self, user_id: int) -> bool:
        """Проверка, разрешен ли доступ пользователю"""
        user_id_str = str(user_id)
        return user_id_str in self.users and self.users[user_id_str].get('active', False)
    
    def get_subscription_status(self, user_id: int) -> dict:
        """Получение статуса подписки пользователя"""
        rec = self.get_user_record(user_id)
        if not rec:
            return {'active': False, 'plan': None, 'expires_at': None, 'days_left': 0}
        
        sub = rec.get('subscription')
        if not sub:
            return {'active': False, 'plan': None, 'expires_at': None, 'days_left': 0}
        
        expires_str = sub.get('expires_at')
        if not expires_str:
            return {'active': False, 'plan': sub.get('plan'), 'expires_at': None, 'days_left': 0}
        
        try:
            expires = datetime.fromisoformat(expires_str)
            now = datetime.now()
            days_left = (expires - now).days
            is_active = days_left > 0
            
            return {
                'active': is_active,
                'plan': sub.get('plan'),
                'expires_at': expires_str,
                'days_left': max(0, days_left),
                'plan_info': SUBSCRIPTION_PLANS.get(sub.get('plan'), {})
            }
        except Exception:
            return {'active': False, 'plan': sub.get('plan'), 'expires_at': expires_str, 'days_left': 0}
    
    def set_subscription(self, user_id: int, plan: str, days: int = None):
        """Установка подписки пользователю"""
        rec = self.ensure_user_record(user_id)
        if plan not in SUBSCRIPTION_PLANS:
            return False
        
        plan_info = SUBSCRIPTION_PLANS[plan]
        days = days or plan_info['days']
        expires_at = datetime.now() + timedelta(days=days)
        
        rec['subscription'] = {
            'plan': plan,
            'started_at': datetime.now().isoformat(),
            'expires_at': expires_at.isoformat(),
            'days': days,
        }
        rec['active'] = True  # Автоматически активируем при выдаче подписки
        self.save_users()
        logger.info(f"Подписка {plan} выдана пользователю {user_id} на {days} дней")
        return True
    
    def add_key_for_user(self, user_id: int, client_name: str, file_path: str):
        """Добавление ключа пользователю"""
        rec = self.ensure_user_record(user_id)
        keys = rec.get('keys', [])
        keys.append({
            'client': client_name,
            'path': file_path,
            'created_at': datetime.now().isoformat(),
        })
        rec['keys'] = keys
        self.save_users()
    
    def get_user_keys(self, user_id: int):
        """Получение списка ключей пользователя"""
        rec = self.get_user_record(user_id) or {}
        return rec.get('keys', [])
    
    def remove_key_from_user(self, user_id: int, client_name: str):
        """Удаление ключа у пользователя"""
        rec = self.get_user_record(user_id)
        if not rec:
            return False
        keys = rec.get('keys', [])
        rec['keys'] = [k for k in keys if k.get('client') != client_name]
        self.save_users()
        return True
    
    def can_create_key(self, user_id: int) -> tuple[bool, str]:
        """Проверка возможности создания ключа (подписка + лимит)"""
        sub_status = self.get_subscription_status(user_id)
        
        if not sub_status['active']:
            return False, "❌ У вас нет активной подписки. Оформите подписку для создания ключей."
        
        rec = self.get_user_record(user_id)
        keys = rec.get('keys', []) if rec else []
        plan_info = sub_status.get('plan_info', {})
        max_keys = plan_info.get('max_keys', 0)
        
        if len(keys) >= max_keys:
            return False, f"⚠️ Достигнут лимит ключей: {len(keys)}/{max_keys}. Отзовите старый ключ или улучшите тариф."
        
        return True, ""
    
    def can_create_key_now(self, user_id: int, cooldown_seconds: int = 30) -> bool:
        """Проверка кулдауна (антиспам)"""
        now = time.time()
        last = self._cooldowns.get(user_id, 0)
        if now - last < cooldown_seconds:
            return False
        self._cooldowns[user_id] = now
        return True
    
    def get_all_users(self):
        """Получение списка всех пользователей"""
        return self.users
    
    def get_user_count(self):
        """Получение количества активных пользователей"""
        return sum(1 for u in self.users.values() if u.get('active', False))


# Создаем экземпляр бота
vpn_bot = VPNBot()


# ========== ИНТЕГРАЦИЯ С OPENVPN СКРИПТОМ ==========

async def run_openvpn_script(stdin_data: str | None = None, env_overrides: dict | None = None) -> tuple[int, str, str]:
    """Выполнить скрипт openvpn-install.sh"""
    if not os.path.isfile(OPENVPN_INSTALL_PATH):
        return (127, '', f"Скрипт не найден: {OPENVPN_INSTALL_PATH}")
    
    bash = 'bash'
    cmd = [bash, OPENVPN_INSTALL_PATH]
    if OPENVPN_USE_SUDO:
        cmd = ['sudo'] + cmd
    
    env = os.environ.copy()
    if env_overrides:
        env.update(env_overrides)
    
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE if stdin_data is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except Exception as e:
        return (126, '', str(e))
    
    stdout_bytes, stderr_bytes = await proc.communicate(input=stdin_data.encode() if stdin_data is not None else None)
    return (proc.returncode, stdout_bytes.decode(errors='ignore'), stderr_bytes.decode(errors='ignore'))


async def run_root_commands(commands: list[list[str]], cwd: str | None = None) -> tuple[int, str, str]:
    """Выполнить последовательно команды от root"""
    aggregate_out = []
    aggregate_err = []
    ret = 0
    for cmd in commands:
        exec_cmd = cmd
        if OPENVPN_USE_SUDO:
            exec_cmd = ['sudo'] + cmd
        try:
            proc = await asyncio.create_subprocess_exec(
                *exec_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
            )
        except Exception as e:
            return (126, '', str(e))
        out_b, err_b = await proc.communicate()
        ret = proc.returncode
        aggregate_out.append(out_b.decode(errors='ignore'))
        aggregate_err.append(err_b.decode(errors='ignore'))
        if ret != 0:
            break
    return (ret, "\n".join(aggregate_out), "\n".join(aggregate_err))


def _possible_ovpn_paths(client: str) -> list[str]:
    """Возможные пути к сгенерированному .ovpn файлу"""
    return [
        f"/root/{client}.ovpn",
        os.path.expanduser(f"~/{client}.ovpn"),
        f"/home/{client}/{client}.ovpn",
        f"/home/ubuntu/{client}.ovpn",
        f"/home/ec2-user/{client}.ovpn",
    ]


async def revoke_client_by_name(client: str) -> tuple[int, str, str]:
    """Отозвать клиентский сертификат по имени"""
    easy_dir = '/etc/openvpn/easy-rsa'
    cmds = [
        ['./easyrsa', '--batch', 'revoke', client],
        ['bash', '-lc', 'EASYRSA_CRL_DAYS=3650 ./easyrsa gen-crl'],
        ['bash', '-lc', 'rm -f /etc/openvpn/crl.pem'],
        ['bash', '-lc', 'cp /etc/openvpn/easy-rsa/pki/crl.pem /etc/openvpn/crl.pem'],
        ['bash', '-lc', 'chmod 644 /etc/openvpn/crl.pem'],
        ['bash', '-lc', f"find /home/ -maxdepth 2 -name '{client}.ovpn' -delete"],
        ['bash', '-lc', f"rm -f '/root/{client}.ovpn'"],
        ['bash', '-lc', f"sed -i '/^{client},.*/d' /etc/openvpn/ipp.txt || true"],
        ['bash', '-lc', 'cp /etc/openvpn/easy-rsa/pki/index.txt{,.bk}'],
    ]
    return await run_root_commands(cmds, cwd=easy_dir)


# ========== UI ФУНКЦИИ ==========

def render_main_menu(user_id: int, full_name: str | None = None) -> tuple[str, InlineKeyboardMarkup]:
    """Рендер главного меню"""
    is_admin = vpn_bot.is_admin(user_id)
    allowed = vpn_bot.is_user_allowed(user_id)
    sub_status = vpn_bot.get_subscription_status(user_id)
    keys = vpn_bot.get_user_keys(user_id)
    
    status_badge = '✅ Доступ разрешён' if allowed else '❌ Доступ закрыт'
    name_line = f"{full_name}" if full_name else f"User {user_id}"
    
    # Информация о подписке
    if sub_status['active']:
        plan_name = sub_status.get('plan_info', {}).get('name', sub_status['plan'])
        days_left = sub_status['days_left']
        sub_info = f"💳 Подписка: <b>{plan_name}</b> · {days_left} дней"
    else:
        sub_info = "💳 Подписка: <b>Неактивна</b>"
    
    header = (
        f"🛡️ <b>VPN Кабинет</b>\n\n"
        f"👤 <b>{name_line}</b>\n"
        f"🔐 {status_badge}\n"
        f"{sub_info}\n"
        f"🔑 Ключи: <b>{len(keys)}/{sub_status.get('plan_info', {}).get('max_keys', 0) if sub_status['active'] else 0}</b>\n"
    )
    
    rows = [
        [InlineKeyboardButton("💳 Оформить подписку", callback_data='menu_subscribe')],
        [InlineKeyboardButton("📱 Создать ключ", callback_data='menu_create_key')],
        [InlineKeyboardButton("🔑 Мои ключи", callback_data='menu_my_keys')],
        [InlineKeyboardButton("📊 Статистика", callback_data='menu_stats'), InlineKeyboardButton("🛠️ Настройки", callback_data='menu_settings')],
    ]
    if is_admin:
        rows.append([InlineKeyboardButton("👑 Панель управления", callback_data='menu_admin')])
    
    return header, InlineKeyboardMarkup(rows)


# ========== ОБРАБОТЧИКИ КОМАНД ==========

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик команды /start"""
    user_id = update.effective_user.id
    name = update.effective_user.full_name
    
    # Сохраняем информацию о пользователе
    vpn_bot.ensure_user_record(user_id, update.effective_user.username, name)
    
    header, markup = render_main_menu(user_id, name)
    await update.message.reply_html(header, reply_markup=markup)


async def menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда /menu"""
    user_id = update.effective_user.id
    header, markup = render_main_menu(user_id, update.effective_user.full_name)
    await update.message.reply_html(header, reply_markup=markup)


async def check_access(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Проверка доступа пользователя"""
    user_id = update.effective_user.id
    name = update.effective_user.full_name
    
    allowed = vpn_bot.is_user_allowed(user_id)
    sub_status = vpn_bot.get_subscription_status(user_id)
    
    if allowed and sub_status['active']:
        plan_name = sub_status.get('plan_info', {}).get('name', sub_status['plan'])
        days_left = sub_status['days_left']
        await update.message.reply_text(
            f"✅ {name}, у вас есть доступ к VPN.\n"
            f"💳 Подписка: {plan_name} ({days_left} дней)\n"
            f"🔑 Ключей: {len(vpn_bot.get_user_keys(user_id))}"
        )
    elif allowed:
        await update.message.reply_text(
            f"⚠️ {name}, доступ разрешён, но подписка неактивна.\nОформите подписку для создания ключей."
        )
    else:
        await update.message.reply_text(f"❌ {name}, у вас нет доступа к VPN.")


# ========== АДМИН КОМАНДЫ ==========

async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Панель администратора"""
    user_id = update.effective_user.id
    
    if not vpn_bot.is_admin(user_id):
        await update.message.reply_text("❌ У вас нет прав администратора.")
        return
    
    keyboard = [
        [InlineKeyboardButton("📋 Список пользователей", callback_data='admin_list_users')],
        [InlineKeyboardButton("➕ Добавить пользователя", callback_data='admin_add_user')],
        [InlineKeyboardButton("📊 Статистика", callback_data='admin_stats')],
        [InlineKeyboardButton("⚡ Быстрые действия", callback_data='admin_quick')],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    await update.message.reply_text(
        "🔐 <b>Панель администратора</b>",
        reply_markup=reply_markup,
        parse_mode='HTML'
    )


async def add_user_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Добавление пользователя"""
    user_id = update.effective_user.id
    
    if not vpn_bot.is_admin(user_id):
        await update.message.reply_text("❌ У вас нет прав администратора.")
        return
    
    # Приоритет аргументам команды
    if context.args:
        target_id = None
        try:
            if context.args[0].startswith('@'):
                username = context.args[0][1:]
                # Пробуем найти через API
                try:
                    bot = context.bot
                    user_info = await bot.get_chat(f"@{username}")
                    target_id = user_info.id
                    target_username = user_info.username
                    target_name = user_info.first_name or ''
                    if getattr(user_info, 'last_name', None):
                        target_name = (target_name + ' ' + user_info.last_name).strip()
                except Exception:
                    await update.message.reply_text(f"❌ Пользователь @{username} не найден.")
                    return
            else:
                target_id = int(context.args[0])
                try:
                    bot = context.bot
                    user_info = await bot.get_chat(target_id)
                    target_username = user_info.username
                    target_name = user_info.first_name or ''
                    if getattr(user_info, 'last_name', None):
                        target_name = (target_name + ' ' + user_info.last_name).strip()
                except Exception:
                    target_username = None
                    target_name = f"User {target_id}"
            
            vpn_bot.add_user(target_id, target_username, target_name)
            await update.message.reply_text(
                f"✅ Пользователь {target_name}\n"
                f"ID: {target_id}\n"
                f"Добавлен в список разрешенных."
            )
        except ValueError:
            await update.message.reply_text("❌ Неверный формат user_id.")
        except Exception as e:
            logger.error(f"Ошибка при добавлении пользователя: {e}")
            await update.message.reply_text(f"❌ Ошибка: {str(e)}")
        return
    
    # Если нет аргументов, проверяем reply
    if update.message.reply_to_message:
        target_user = update.message.reply_to_message.from_user
        if target_user.is_bot:
            await update.message.reply_text("❌ Нельзя добавлять бота.")
            return
        
        target_id = target_user.id
        target_username = target_user.username
        target_name = target_user.full_name
        
        vpn_bot.add_user(target_id, target_username, target_name)
        await update.message.reply_text(
            f"✅ Пользователь {target_name} (@{target_username or 'N/A'})\n"
            f"ID: {target_id}\n"
            f"Добавлен в список разрешенных."
        )
        return
    
    await update.message.reply_text(
        "❌ Неверный формат команды.\n\n"
        "Используйте:\n"
        "1. Ответьте на сообщение пользователя командой /add\n"
        "2. /add <user_id>\n"
        "3. /add @username"
    )


async def remove_user_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Удаление пользователя"""
    user_id = update.effective_user.id
    
    if not vpn_bot.is_admin(user_id):
        await update.message.reply_text("❌ У вас нет прав администратора.")
        return
    
    if not context.args:
        await update.message.reply_text("❌ Используйте: /remove <user_id>")
        return
    
    try:
        target_id = int(context.args[0])
        if vpn_bot.remove_user(target_id):
            await update.message.reply_text(f"✅ Пользователь {target_id} удален.")
        else:
            await update.message.reply_text(f"❌ Пользователь {target_id} не найден.")
    except ValueError:
        await update.message.reply_text("❌ Неверный формат user_id.")


async def toggle_user_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Переключение статуса пользователя"""
    user_id = update.effective_user.id
    
    if not vpn_bot.is_admin(user_id):
        await update.message.reply_text("❌ У вас нет прав администратора.")
        return
    
    if not context.args:
        await update.message.reply_text("❌ Используйте: /toggle <user_id>")
        return
    
    try:
        target_id = int(context.args[0])
        status = vpn_bot.toggle_user(target_id)
        if status is not None:
            status_text = "активирован" if status else "деактивирован"
            await update.message.reply_text(f"✅ Пользователь {target_id} {status_text}.")
        else:
            await update.message.reply_text(f"❌ Пользователь {target_id} не найден.")
    except ValueError:
        await update.message.reply_text("❌ Неверный формат user_id.")


async def give_subscription_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Выдача подписки пользователю (админ)"""
    user_id = update.effective_user.id
    
    if not vpn_bot.is_admin(user_id):
        await update.message.reply_text("❌ У вас нет прав администратора.")
        return
    
    if len(context.args) < 2:
        await update.message.reply_text(
            "❌ Используйте: /give_sub <user_id> <plan> [days]\n\n"
            "Планы: basic, premium, vip\n"
            "Пример: /give_sub 123456789 premium 30"
        )
        return
    
    try:
        target_id = int(context.args[0])
        plan = context.args[1].lower()
        days = int(context.args[2]) if len(context.args) > 2 else None
        
        if plan not in SUBSCRIPTION_PLANS:
            await update.message.reply_text(f"❌ Неверный план. Доступны: {', '.join(SUBSCRIPTION_PLANS.keys())}")
            return
        
        if vpn_bot.set_subscription(target_id, plan, days):
            plan_info = SUBSCRIPTION_PLANS[plan]
            days_str = f"{days} дней" if days else f"{plan_info['days']} дней (по умолчанию)"
            await update.message.reply_text(
                f"✅ Подписка <b>{plan_info['name']}</b> выдана пользователю {target_id}\n"
                f"Срок: {days_str}",
                parse_mode='HTML'
            )
        else:
            await update.message.reply_text("❌ Ошибка выдачи подписки.")
    except ValueError:
        await update.message.reply_text("❌ Неверный формат. Используйте: /give_sub <user_id> <plan> [days]")
    except Exception as e:
        logger.error(f"Ошибка выдачи подписки: {e}")
        await update.message.reply_text(f"❌ Ошибка: {str(e)}")


# ========== VPN КОМАНДЫ ==========

async def vpn_install_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Установка OpenVPN"""
    user_id = update.effective_user.id
    if not vpn_bot.is_admin(user_id):
        await update.message.reply_text("❌ У вас нет прав администратора.")
        return
    
    await update.message.reply_text("🚀 Запускаю установку OpenVPN... Это может занять несколько минут.")
    
    code, out, err = await run_openvpn_script(stdin_data=None, env_overrides={
        'AUTO_INSTALL': 'y',
    })
    
    if code == 0:
        text = out[-3500:] if out else 'Установка завершена.'
        await update.message.reply_text(f"✅ Готово.\n\n{text}")
    else:
        combined = (out + '\n' + err).strip()
        await update.message.reply_text(f"❌ Ошибка установки (код {code}).\n\n{combined[-3500:]}")


async def vpn_add_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Добавление клиента OpenVPN"""
    user_id = update.effective_user.id
    if not vpn_bot.is_admin(user_id):
        await update.message.reply_text("❌ У вас нет прав администратора.")
        return
    
    if not context.args:
        await update.message.reply_text("❌ Используйте: /vpn_add <client_name> [pass=1|2]")
        return
    
    client = context.args[0]
    pass_choice = '1'
    for arg in context.args[1:]:
        if arg.startswith('pass='):
            v = arg.split('=', 1)[1].strip()
            if v in ('1', '2'):
                pass_choice = v
    
    await update.message.reply_text(f"➕ Добавляю клиента '{client}'...")
    
    stdin_lines = ['1', client, pass_choice]
    stdin_payload = "\n".join(stdin_lines) + "\n"
    
    code, out, err = await run_openvpn_script(stdin_data=stdin_payload)
    
    if code != 0:
        combined = (out + '\n' + err).strip()
        await update.message.reply_text(f"❌ Ошибка добавления клиента (код {code}).\n\n{combined[-3500:]}")
        return
    
    ovpn_path = None
    for p in _possible_ovpn_paths(client):
        if os.path.isfile(p):
            ovpn_path = p
            break
    
    if ovpn_path:
        try:
            with open(ovpn_path, 'rb') as f:
                await update.message.reply_document(
                    document=f,
                    filename=os.path.basename(ovpn_path),
                    caption=f"✅ Клиент '{client}' добавлен. Вот ваш .ovpn файл."
                )
            vpn_bot.add_key_for_user(user_id, client, ovpn_path)
            return
        except Exception as e:
            await update.message.reply_text(f"✅ Клиент создан, но не удалось отправить файл: {e}\nПуть: {ovpn_path}")
            return
    
    text = out[-3500:] if out else 'Клиент добавлен, но .ovpn файл не найден.'
    await update.message.reply_text(f"⚠️ {text}")


async def vpn_revoke_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Отзыв клиента OpenVPN"""
    user_id = update.effective_user.id
    
    if not context.args:
        await update.message.reply_text("❌ Используйте: /vpn_revoke <client_name>")
        return
    
    client = context.args[0]
    
    # Проверка прав: админ или владелец ключа
    is_owner = any(k.get('client') == client for k in vpn_bot.get_user_keys(user_id))
    if not (vpn_bot.is_admin(user_id) or is_owner):
        await update.message.reply_text("❌ Нет прав отозвать этот ключ.")
        return
    
    await update.message.reply_text(f"⛔ Отзываю ключ: {client}...")
    
    code, out, err = await revoke_client_by_name(client)
    
    if code == 0:
        # Удаляем ключ у всех пользователей
        changed = False
        for uid, rec in list(vpn_bot.users.items()):
            before = len(rec.get('keys', []))
            rec['keys'] = [k for k in rec.get('keys', []) if k.get('client') != client]
            if len(rec['keys']) != before:
                changed = True
        if changed:
            vpn_bot.save_users()
        
        await update.message.reply_text(f"✅ Ключ '{client}' отозван.")
    else:
        combined = (out + '\n' + err).strip()
        await update.message.reply_text(f"❌ Ошибка отзыва (код {code}).\n\n{combined[-1500:]}")


# ========== ОБРАБОТЧИКИ КНОПОК ==========

async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик нажатий на кнопки"""
    query = update.callback_query
    user_id = update.effective_user.id
    
    await query.answer()
    
    # Главное меню
    if query.data == 'back_to_main':
        header, markup = render_main_menu(user_id, update.effective_user.full_name)
        await query.edit_message_text(header, reply_markup=markup, parse_mode='HTML')
        return
    
    # Оформление подписки
    if query.data == 'menu_subscribe':
        if not vpn_bot.is_user_allowed(user_id):
            await query.edit_message_text(
                "❌ Сначала получите доступ.\nОбратитесь к администратору.",
                parse_mode='HTML'
            )
            return
        
        text = "<b>💳 Оформление подписки</b>\n\n"
        text += "Выберите тариф:\n\n"
        
        rows = []
        for plan_key, plan_info in SUBSCRIPTION_PLANS.items():
            text += f"<b>{plan_info['name']}</b>\n"
            text += f"💰 Цена: {plan_info['price']} руб.\n"
            text += f"📅 Срок: {plan_info['days']} дней\n"
            text += f"🔑 Лимит ключей: {plan_info['max_keys']}\n\n"
            rows.append([InlineKeyboardButton(
                f"💳 {plan_info['name']} - {plan_info['price']}₽",
                callback_data=f"subscribe:{plan_key}"
            )])
        
        rows.append([InlineKeyboardButton("🔙 Назад", callback_data='back_to_main')])
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(rows), parse_mode='HTML')
        return
    
    # Подтверждение подписки
    if query.data.startswith('subscribe:'):
        plan_key = query.data.split(':', 1)[1]
        if plan_key not in SUBSCRIPTION_PLANS:
            await query.answer("Неверный план")
            return
        
        plan_info = SUBSCRIPTION_PLANS[plan_key]
        
        # TODO: Здесь должна быть интеграция с платёжной системой
        # Пока делаем заглушку - админ может выдать вручную через /give_sub
        await query.edit_message_text(
            f"<b>💳 Оформление подписки {plan_info['name']}</b>\n\n"
            f"💰 Сумма: <b>{plan_info['price']} руб.</b>\n"
            f"📅 Срок: {plan_info['days']} дней\n"
            f"🔑 Лимит ключей: {plan_info['max_keys']}\n\n"
            f"⚠️ <b>Оплата временно недоступна через бота.</b>\n\n"
            f"Обратитесь к администратору для оформления подписки.\n"
            f"Или используйте команду (админ):\n"
            f"<code>/give_sub {user_id} {plan_key}</code>",
            parse_mode='HTML'
        )
        return
    
    # Создание ключа
    if query.data == 'menu_create_key':
        if not vpn_bot.is_user_allowed(user_id):
            await query.edit_message_text("❌ Доступ запрещён. Обратитесь к администратору.", parse_mode='HTML')
            return
        
        can_create, reason = vpn_bot.can_create_key(user_id)
        if not can_create:
            await query.edit_message_text(reason, parse_mode='HTML')
            return
        
        if not vpn_bot.can_create_key_now(user_id):
            await query.edit_message_text("⏳ Слишком часто. Попробуйте через несколько секунд.", parse_mode='HTML')
            return
        
        rec = vpn_bot.ensure_user_record(user_id, update.effective_user.username, update.effective_user.full_name)
        keys = rec.get('keys', [])
        max_keys = rec.get('subscription', {}).get('plan')
        if max_keys:
            max_keys = SUBSCRIPTION_PLANS.get(max_keys, {}).get('max_keys', 5)
        else:
            max_keys = 5
        
        client = f"tg_{user_id}_{int(time.time())}"
        await query.edit_message_text(f"🔄 Создаю ключ: <code>{client}</code>...", parse_mode='HTML')
        
        stdin_lines = ['1', client, '1']
        stdin_payload = "\n".join(stdin_lines) + "\n"
        code, out, err = await run_openvpn_script(stdin_data=stdin_payload)
        
        if code != 0:
            combined = (out + '\n' + err).strip()
            await query.edit_message_text(
                f"❌ Ошибка создания ключа (код {code}).\n\n<code>{combined[-1000:]}</code>",
                parse_mode='HTML'
            )
            return
        
        ovpn_path = None
        for p in _possible_ovpn_paths(client):
            if os.path.isfile(p):
                ovpn_path = p
                break
        
        if ovpn_path:
            vpn_bot.add_key_for_user(user_id, client, ovpn_path)
            try:
                with open(ovpn_path, 'rb') as f:
                    await context.bot.send_document(
                        chat_id=update.effective_chat.id,
                        document=f,
                        filename=os.path.basename(ovpn_path),
                        caption=f"✅ Ключ создан: <code>{client}</code>",
                        parse_mode='HTML'
                    )
                # Возвращаем в меню
                header, markup = render_main_menu(user_id, update.effective_user.full_name)
                await context.bot.send_message(
                    chat_id=update.effective_chat.id,
                    text=header,
                    reply_markup=markup,
                    parse_mode='HTML'
                )
                return
            except Exception as e:
                await query.edit_message_text(
                    f"✅ Ключ создан, но не удалось отправить файл: {e}\nПуть: {ovpn_path}",
                    parse_mode='HTML'
                )
                return
        
        await query.edit_message_text(
            "⚠️ Ключ создан, но файл не найден. Обратитесь к администратору.",
            parse_mode='HTML'
        )
        return
    
    # Мои ключи
    if query.data == 'menu_my_keys':
        keys = vpn_bot.get_user_keys(user_id)
        if not keys:
            await query.edit_message_text(
                "<b>🔑 Мои ключи</b>\n\nПока ключей нет. Нажмите «Создать ключ».",
                parse_mode='HTML'
            )
            return
        
        ordered = sorted(keys, key=lambda x: x.get('created_at', ''), reverse=True)
        text_lines = ["<b>🔑 Мои ключи</b>\n"]
        kb_rows = []
        
        for i, k in enumerate(ordered, start=1):
            created = (k.get('created_at', '')[:19].replace('T', ' '))
            text_lines.append(f"{i}. <code>{k.get('client')}</code>\n   📅 {created}")
            kb_rows.append([
                InlineKeyboardButton(f"📄 {i}", callback_data=f"key_dl:{i}"),
                InlineKeyboardButton(f"🗑 {i}", callback_data=f"key_revoke:{i}")
            ])
        
        kb_rows.append([InlineKeyboardButton("🔙 Назад", callback_data='back_to_main')])
        await query.edit_message_text(
            "\n".join(text_lines),
            reply_markup=InlineKeyboardMarkup(kb_rows),
            parse_mode='HTML'
        )
        return
    
    # Скачать ключ
    if query.data.startswith('key_dl:'):
        try:
            idx = int(query.data.split(':', 1)[1])
        except Exception:
            await query.answer("Неверный номер")
            return
        
        keys = vpn_bot.get_user_keys(user_id)
        ordered = sorted(keys, key=lambda x: x.get('created_at', ''), reverse=True)
        
        if idx < 1 or idx > len(ordered):
            await query.answer("Неверный номер")
            return
        
        item = ordered[idx - 1]
        path = item.get('path')
        
        if not path or not os.path.isfile(path):
            await query.answer("Файл не найден")
            return
        
        try:
            with open(path, 'rb') as f:
                await context.bot.send_document(
                    chat_id=update.effective_chat.id,
                    document=f,
                    filename=os.path.basename(path),
                    caption=f"🔑 <code>{item.get('client')}</code>",
                    parse_mode='HTML'
                )
        except Exception as e:
            await query.answer("Ошибка отправки")
        return
    
    # Отозвать ключ
    if query.data.startswith('key_revoke:'):
        try:
            idx = int(query.data.split(':', 1)[1])
        except Exception:
            await query.answer("Неверный номер")
            return
        
        keys = vpn_bot.get_user_keys(user_id)
        ordered = sorted(keys, key=lambda x: x.get('created_at', ''), reverse=True)
        
        if idx < 1 or idx > len(ordered):
            await query.answer("Неверный номер")
            return
        
        item = ordered[idx - 1]
        client_name = item.get('client')
        
        await query.edit_message_text(f"⛔ Отзываю ключ: <code>{client_name}</code>...", parse_mode='HTML')
        
        code, out, err = await revoke_client_by_name(client_name)
        
        if code == 0:
            vpn_bot.remove_key_from_user(user_id, client_name)
            await context.bot.send_message(
                chat_id=update.effective_chat.id,
                text=f"✅ Ключ отозван: <code>{client_name}</code>",
                parse_mode='HTML'
            )
            # Возвращаем в меню
            header, markup = render_main_menu(user_id, update.effective_user.full_name)
            await context.bot.send_message(
                chat_id=update.effective_chat.id,
                text=header,
                reply_markup=markup,
                parse_mode='HTML'
            )
        else:
            combined = (out + '\n' + err).strip()
            await context.bot.send_message(
                chat_id=update.effective_chat.id,
                text=f"❌ Ошибка отзыва (код {code}).\n\n<code>{combined[-1000:]}</code>",
                parse_mode='HTML'
            )
        return
    
    # Статистика
    if query.data == 'menu_stats':
        sub_status = vpn_bot.get_subscription_status(user_id)
        keys = vpn_bot.get_user_keys(user_id)
        
        text = "<b>📊 Ваша статистика</b>\n\n"
        if sub_status['active']:
            plan_name = sub_status.get('plan_info', {}).get('name', sub_status['plan'])
            text += f"💳 Подписка: <b>{plan_name}</b>\n"
            text += f"📅 Осталось дней: <b>{sub_status['days_left']}</b>\n"
        else:
            text += "💳 Подписка: <b>Неактивна</b>\n"
        
        text += f"🔑 Создано ключей: <b>{len(keys)}</b>\n"
        
        kb = [[InlineKeyboardButton("🔙 Назад", callback_data='back_to_main')]]
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML')
        return
    
    # Настройки
    if query.data == 'menu_settings':
        await query.edit_message_text(
            "<b>🛠️ Настройки</b>\n\nЗдесь будут настройки профиля и уведомлений.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data='back_to_main')]]),
            parse_mode='HTML'
        )
        return
    
    # Админ панель
    if query.data == 'menu_admin':
        if not vpn_bot.is_admin(user_id):
            await query.edit_message_text("❌ У вас нет прав администратора.", parse_mode='HTML')
            return
        
        admin_rows = [
            [InlineKeyboardButton("📈 Общая статистика", callback_data='admin_stats')],
            [InlineKeyboardButton("👥 Управление пользователями", callback_data='admin_users')],
            [InlineKeyboardButton("⚡ Быстрые действия", callback_data='admin_quick')],
            [InlineKeyboardButton("🔧 Системные настройки", callback_data='admin_system')],
            [InlineKeyboardButton("🔙 Назад", callback_data='back_to_main')],
        ]
        await query.edit_message_text(
            "<b>👑 Панель управления</b>\n\nДобро пожаловать в административный раздел.",
            reply_markup=InlineKeyboardMarkup(admin_rows),
            parse_mode='HTML'
        )
        return
    
    # Админ: статистика
    if query.data == 'admin_stats':
        if not vpn_bot.is_admin(user_id):
            await query.answer("❌ Нет прав")
            return
        
        total_users = len(vpn_bot.get_all_users())
        active_users = vpn_bot.get_user_count()
        
        # Подсчет подписок
        active_subs = 0
        total_keys = 0
        for uid, rec in vpn_bot.users.items():
            sub_status = vpn_bot.get_subscription_status(int(uid))
            if sub_status['active']:
                active_subs += 1
            total_keys += len(rec.get('keys', []))
        
        text = (
            "<b>📈 Общая статистика</b>\n\n"
            f"👥 Всего пользователей: <b>{total_users}</b>\n"
            f"✅ Активных: <b>{active_users}</b>\n"
            f"💳 Активных подписок: <b>{active_subs}</b>\n"
            f"🔑 Всего ключей: <b>{total_keys}</b>\n"
        )
        
        kb = [[InlineKeyboardButton("🔙 Назад", callback_data='menu_admin')]]
        await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML')
        return
    
    # Админ: управление пользователями
    if query.data == 'admin_users':
        if not vpn_bot.is_admin(user_id):
            await query.answer("❌ Нет прав")
            return
        
        await query.edit_message_text(
            "<b>👥 Управление пользователями</b>\n\n"
            "Используйте команды:\n"
            "• <code>/add &lt;user_id&gt;</code> - добавить\n"
            "• <code>/remove &lt;user_id&gt;</code> - удалить\n"
            "• <code>/toggle &lt;user_id&gt;</code> - активировать/деактивировать\n"
            "• <code>/give_sub &lt;user_id&gt; &lt;plan&gt;</code> - выдать подписку",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data='menu_admin')]]),
            parse_mode='HTML'
        )
        return
    
    # Админ: быстрые действия
    if query.data == 'admin_quick':
        if not vpn_bot.is_admin(user_id):
            await query.answer("❌ Нет прав")
            return
        
        await query.edit_message_text(
            "<b>⚡ Быстрые действия</b>\n\n"
            "Доступные команды:\n"
            "• <code>/vpn_install</code> - установить OpenVPN\n"
            "• <code>/vpn_add &lt;name&gt;</code> - создать клиента\n"
            "• <code>/vpn_revoke &lt;name&gt;</code> - отозвать ключ",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data='menu_admin')]]),
            parse_mode='HTML'
        )
        return
    
    # Админ: системные настройки
    if query.data == 'admin_system':
        if not vpn_bot.is_admin(user_id):
            await query.answer("❌ Нет прав")
            return
        
        await query.edit_message_text(
            "<b>🔧 Системные настройки</b>\n\nЗдесь будут настройки сервера и лимитов.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data='menu_admin')]]),
            parse_mode='HTML'
        )
        return
    
    # Старые админ-кнопки (для совместимости)
    if query.data == 'admin_list_users':
        if not vpn_bot.is_admin(user_id):
            await query.answer("❌ Нет прав")
            return
        
        users = vpn_bot.get_all_users()
        if not users:
            await query.edit_message_text("📋 Список пользователей пуст.", parse_mode='HTML')
        else:
            text = "<b>📋 Список пользователей</b>\n\n"
            for uid, user_data in list(users.items())[:20]:  # Ограничиваем 20 пользователями
                status = "✅ Активен" if user_data.get('active', False) else "❌ Неактивен"
                username = user_data.get('username', 'N/A')
                name = user_data.get('name', 'N/A')
                sub_status = vpn_bot.get_subscription_status(int(uid))
                sub_info = f"💳 {sub_status.get('plan_info', {}).get('name', 'Нет')}" if sub_status['active'] else "💳 Нет подписки"
                text += f"• <b>{name}</b> (@{username})\nID: {uid}\n{status} | {sub_info}\n\n"
            
            if len(users) > 20:
                text += f"\n... и ещё {len(users) - 20} пользователей"
            
            kb = [[InlineKeyboardButton("🔙 Назад", callback_data='menu_admin')]]
            await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML')
        return
    
    if query.data == 'admin_add_user':
        if not vpn_bot.is_admin(user_id):
            await query.answer("❌ Нет прав")
            return
        
        await query.edit_message_text(
            "<b>➕ Добавление пользователя</b>\n\n"
            "Отправьте команду:\n"
            "• <code>/add &lt;user_id&gt;</code>\n"
            "• <code>/add @username</code>\n"
            "• Или ответьте на сообщение пользователя командой <code>/add</code>",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Назад", callback_data='menu_admin')]]),
            parse_mode='HTML'
        )
        return


# ========== ОСНОВНАЯ ФУНКЦИЯ ==========

def main():
    """Основная функция запуска бота"""
    token = os.getenv('TELEGRAM_BOT_TOKEN')
    
    if not token:
        if os.path.exists('token.txt'):
            with open('token.txt', 'r') as f:
                token = f.read().strip()
        else:
            print("❌ Ошибка: Токен бота не найден!")
            print("Создайте файл token.txt и поместите туда токен бота")
            print("Или установите переменную окружения TELEGRAM_BOT_TOKEN")
            return
    
    application = Application.builder().token(token).build()
    
    # Регистрируем обработчики команд
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("menu", menu_command))
    application.add_handler(CommandHandler("check", check_access))
    application.add_handler(CommandHandler("admin", admin_panel))
    application.add_handler(CommandHandler("add", add_user_command))
    application.add_handler(CommandHandler("remove", remove_user_command))
    application.add_handler(CommandHandler("toggle", toggle_user_command))
    application.add_handler(CommandHandler("give_sub", give_subscription_command))
    application.add_handler(CommandHandler("vpn_install", vpn_install_command))
    application.add_handler(CommandHandler("vpn_add", vpn_add_command))
    application.add_handler(CommandHandler("vpn_revoke", vpn_revoke_command))
    application.add_handler(CallbackQueryHandler(button_handler))
    
    # Обработчик для сохранения пользователей при первом обращении
    async def save_user_info(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if update.message and update.message.from_user:
            user = update.message.from_user
            vpn_bot.ensure_user_record(user.id, user.username, user.full_name)
    
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, save_user_info), group=1)
    
    print("🤖 Бот запущен!")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == '__main__':
    main()
