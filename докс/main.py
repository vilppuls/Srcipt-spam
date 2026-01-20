import asyncio
import json
import time
import random
import re
from datetime import datetime, timedelta
from telethon import TelegramClient, events
from telethon.tl.types import InputPeerEmpty, ChannelParticipantsSearch
from telethon.errors import FloodWaitError, UserNotParticipantError, ChatWriteForbiddenError
from telethon.tl.functions.channels import JoinChannelRequest
import os

def clean_markdown(text):
    if not text:
        return text
    text = re.sub(r'\*\*(.*?)\*\*', r'\1', text)
    text = re.sub(r'__(.*?)__', r'\1', text)
    text = re.sub(r'\*(.*?)\*', r'\1', text)
    text = re.sub(r'_(.*?)_', r'\1', text)
    text = re.sub(r'~~(.*?)~~', r'\1', text)
    text = re.sub(r'\|\|(.*?)\|\|', r'\1', text)
    text = re.sub(r'`(.*?)`', r'\1', text)
    text = re.sub(r'```(.*?)```', r'\1', text, flags=re.DOTALL)
    text = re.sub(r'\\([*_~`|\\])', r'\1', text)
    return text

class TelegramBroadcaster:
    def __init__(self):
        self.api_id = int(os.getenv("API_ID", "0"))
        self.api_hash = os.getenv("API_HASH", "")
        self.session_name = 'broadcaster_session'
        self.client = None

        self.broadcast_text = None
        self.broadcast_entities = None
        self.broadcast_sticker_id = None
        self.broadcast_file = None
        self.target_chats = []
        self.users = []
        self.is_broadcasting = False

        self.config_file = 'broadcast_config.json'

        self.waiting_for_text = False
        self.waiting_chat_id = None

        self.next_broadcast_time = None

        self.min_interval = 30
        self.max_interval = 60

    async def init_client(self):
        if self.api_id is None or self.api_hash is None:
            print("Пожалуйста, вставьте ваши api_id и api_hash в переменные окружения API_ID и API_HASH")
            return False

        self.client = TelegramClient(self.session_name, self.api_id, self.api_hash)

        try:
            await self.client.start()
        except Exception as e:
            print(f"❌ Ошибка аутентификации: {str(e)}")
            return False

        self.load_config()

        self.setup_handlers()

        await self.force_update_chats_and_users()
        asyncio.create_task(self.auto_update_chats_and_users())

        print("Клиент успешно запущен!")
        return True

    async def auto_update_chats_and_users(self):
        while True:
            try:
                dialogs = await self.client.get_dialogs(limit=None)
                new_chats = []
                new_users = []
                for dialog in dialogs:
                    if dialog.is_group or (dialog.is_channel and hasattr(dialog.entity, 'megagroup') and getattr(dialog.entity, 'megagroup', False)):
                        chat_id = dialog.id
                        if chat_id not in [c['id'] for c in self.target_chats]:
                            new_chats.append({
                                'id': chat_id,
                                'title': dialog.title,
                                'username': getattr(dialog.entity, 'username', None)
                            })
                            try:
                                participants = await self.client.get_participants(dialog.id)
                                for p in participants:
                                    if not p.bot and p.id not in [u['id'] for u in self.users]:
                                        new_users.append({'id': p.id, 'username': p.username})
                            except Exception:
                                pass

                if new_chats:
                    self.target_chats.extend(new_chats)
                if new_users:
                    self.users.extend(new_users)

                if new_chats or new_users:
                    self.save_config()

            except Exception as e:
                pass
            await asyncio.sleep(300)

    async def force_update_chats_and_users(self):
        try:
            dialogs = await self.client.get_dialogs(limit=None)

            new_chats = []
            new_users = []
            existing_chat_ids = [c['id'] for c in self.target_chats]

            for dialog in dialogs:
                if dialog.is_group or (dialog.is_channel and hasattr(dialog.entity, 'megagroup') and getattr(dialog.entity, 'megagroup', False)):
                    chat_id = dialog.id
                    if chat_id not in existing_chat_ids:
                        new_chats.append({
                            'id': chat_id,
                            'title': dialog.title,
                            'username': getattr(dialog.entity, 'username', None)
                        })
                        try:
                            participants = await self.client.get_participants(dialog.id)
                            for p in participants:
                                if not p.bot and p.id not in [u['id'] for u in self.users]:
                                    new_users.append({'id': p.id, 'username': p.username})
                        except Exception:
                            pass

            if new_chats:
                self.target_chats.extend(new_chats)
            if new_users:
                self.users.extend(new_users)

            if new_chats or new_users:
                self.save_config()

        except Exception as e:
            pass

    def setup_handlers(self):

        @self.client.on(events.NewMessage(pattern='/text'))
        async def handle_text_command(event):
            self.waiting_for_text = True
            self.waiting_chat_id = event.chat_id
            await event.respond("📝 Теперь перешлите сообщение с прем эмодзи или стикерами для рассылки")

        @self.client.on(events.NewMessage(pattern='/starttext'))
        async def handle_start_command(event):
            if not self.broadcast_text and not self.broadcast_sticker_id and not self.broadcast_file and not self.broadcast_entities:
                await event.respond("❌ Сначала установите сообщение командой /text")
                return

            if not self.target_chats:
                await event.respond("❌ Список чатов пуст. Они автоматически добавляются.")
                return

            self.is_broadcasting = True

            await self.send_broadcast()

            random_interval_minutes = random.randint(self.min_interval, self.max_interval)
            self.next_broadcast_time = datetime.now() + timedelta(minutes=random_interval_minutes)

            await event.respond("✅ Рассылка начата!")

            asyncio.create_task(self.periodic_broadcast())

        async def update_single_chat(self, username):
            try:
                entity = await self.client.get_entity(username)
                chat_id = entity.id
                title = entity.title
                chat_exists = any(c['id'] == chat_id for c in self.target_chats)
                if not chat_exists:
                    new_chat = {
                        'id': chat_id,
                        'title': title,
                        'username': getattr(entity, 'username', None)
                    }
                    self.target_chats.append(new_chat)

                    try:
                        participants = await self.client.get_participants(entity)
                        for p in participants:
                            if not p.bot and p.id not in [u['id'] for u in self.users]:
                                self.users.append({'id': p.id, 'username': p.username})
                    except Exception:
                        pass

                    self.save_config()
            except Exception as e:
                pass

        @self.client.on(events.NewMessage(pattern=r'/join (\S+)'))
        async def handle_join_command(event):
            link = event.pattern_match.group(1).strip()
            match = re.match(r'(?:https?://)?t\.me/([a-zA-Z0-9_]+)', link)
            if not match:
                await event.respond("❌ Неверная ссылка. Используйте формат: t.me/username или https://t.me/username")
                return

            username = match.group(1)
            try:
                await self.client(JoinChannelRequest(username))
                await event.respond(f"✅ Присоединился к каналу/чату: {username}")
                await update_single_chat(self, username)
            except Exception as e:
                await event.respond(f"❌ Не удалось присоединиться: {str(e)}")

        @self.client.on(events.NewMessage(pattern='/list'))
        async def handle_list_command(event):
            await self.force_update_chats_and_users()

            if not self.target_chats:
                await event.respond("❌ Нет чатов для рассылки")
                return

            message = "📋 Список чатов для рассылки:\n\n"
            for i, chat in enumerate(self.target_chats, 1):
                message += f"{i}. {chat['title']}"
                if chat.get('username'):
                    message += f" (@{chat['username']})"
                message += f" (ID: {chat['id']})\n"

            await event.respond(message)

        @self.client.on(events.NewMessage(pattern=r'/del (\d+)'))
        async def handle_del_command(event):
            try:
                chat_index = int(event.pattern_match.group(1)) - 1

                if 0 <= chat_index < len(self.target_chats):
                    removed_chat = self.target_chats.pop(chat_index)
                    self.save_config()
                    await event.respond(f"✅ Удален чат: {removed_chat['title']}")
                else:
                    await event.respond("❌ Неверный номер чата. Используйте /list для просмотра")
            except (ValueError, IndexError):
                await event.respond("❌ Неверный формат. Используйте: /del номер_чата")

        @self.client.on(events.NewMessage(pattern='/update'))
        async def handle_update_command(event):
            await event.respond("🔄 Обновляю список чатов...")
            await self.force_update_chats_and_users()
            await event.respond(f"✅ Список обновлен. Чатов: {len(self.target_chats)}, пользователей: {len(self.users)}")

        @self.client.on(events.NewMessage(pattern='/allchat'))
        async def handle_allchat_command(event):
            await event.respond("🔄 Добавляю все чаты из сессии...")
            await self.force_update_chats_and_users()
            await event.respond(f"✅ Все доступные чаты добавлены. Чатов: {len(self.target_chats)}, пользователей: {len(self.users)}")

        @self.client.on(events.NewMessage(pattern=r'/settime (\d+)'))
        async def handle_settime_command(event):
            try:
                minutes = int(event.pattern_match.group(1))
                if minutes < 1:
                    await event.respond("❌ Интервал должен быть положительным числом")
                    return

                self.min_interval = minutes
                self.max_interval = minutes
                self.save_config()
                await event.respond(f"✅ Интервал рассылки установлен: {minutes} минут")
            except ValueError:
                await event.respond("❌ Неверный формат. Используйте: /settime количество_минут")

        @self.client.on(events.NewMessage(pattern=r'/setrandom (\d+) (\d+)'))
        async def handle_setrandom_command(event):
            try:
                min_minutes = int(event.pattern_match.group(1))
                max_minutes = int(event.pattern_match.group(2))
                if min_minutes < 1 or max_minutes < min_minutes:
                    await event.respond("❌ Минимальный интервал должен быть положительным, максимальный - больше минимального")
                    return

                self.min_interval = min_minutes
                self.max_interval = max_minutes
                self.save_config()
                await event.respond(f"✅ Случайный интервал установлен: от {min_minutes} до {max_minutes} минут")
            except ValueError:
                await event.respond("❌ Неверный формат. Используйте: /setrandom мин_минут макс_минут")

        @self.client.on(events.NewMessage(pattern='/status'))
        async def handle_status_command(event):
            status_msg = "📊 Текущий статус:\n\n"
            status_msg += f"📝 Сообщение для рассылки: {'✅ Установлено' if (self.broadcast_text or self.broadcast_sticker_id or self.broadcast_file or self.broadcast_entities) else '❌ Не установлено'}\n"
            status_msg += f"💬 Чаты для рассылки: {len(self.target_chats)} шт.\n"
            status_msg += f"👥 Пользователи для ЛС: {len(self.users)} шт.\n"
            if len(self.target_chats) == 0:
                status_msg += "\n\n💡 Для добавления чатов используйте команду /join [ссылка на канал или группу]\nПример: /join https://t.me/channelname\nИли добавьте бота в чаты/группы как администратора"

            status_msg += f"🚀 Рассылка: {'🟢 Активна' if self.is_broadcasting else '🔴 Остановлена'}\n"
            status_msg += f"⏳ Ожидание текста: {'🟡 Да' if self.waiting_for_text else '🔴 Нет'}"

            await event.respond(status_msg)

        @self.client.on(events.NewMessage(pattern='/stop'))
        async def handle_stop_command(event):
            if self.is_broadcasting:
                self.is_broadcasting = False
                self.save_config()
                await event.respond("🛑 Рассылка остановлена!")
            else:
                await event.respond("🛑 Рассылка уже остановлена")

        @self.client.on(events.NewMessage(pattern='/help'))
        async def handle_help_command(event):
            help_msg = "🤖 **Помощь по командам Telegram Broadcaster:**\n\n"
            help_msg += "📝 **Основные команды:**\n"
            help_msg += "`/text` - Запросить сообщение для рассылки (перешлите сообщение с прем эмодзи или стикерами)\n"
            help_msg += "`/join [ссылка]` - Присоединиться к чату по ссылке (t.me/username или https://t.me/username), подписаться, собрать юзеров, добавить в рассылку\n"
            help_msg += "`/starttext` - Начать рассылку (немедленно + по интервалу)\n"
            help_msg += "`/stop` - Остановить рассылку\n"
            help_msg += "`/list` - Показать список чатов для рассылки\n"
            help_msg += "`/del [номер]` - Удалить чат из рассылки\n"
            help_msg += "`/settime [минуты]` - Установить фиксированный интервал рассылки\n"
            help_msg += "`/setrandom [мин] [макс]` - Установить случайный интервал рассылки\n"
            help_msg += "`/status` - Показать текущий статус\n"
            help_msg += "`/help` - Показать эту справку\n\n"
            help_msg += "🔧 **Как использовать:**\n"
            help_msg += "1. `/text` → ввести текст для рассылки\n"
            help_msg += "2. `/join https://t.me/channel_name` → присоединиться и собрать юзеров\n"
            help_msg += "3. `/setrandom 30 90` → случайный интервал 30-90 минут\n"
            help_msg += "4. `/starttext` → начать рассылку\n"
            help_msg += "5. `/stop` → остановить рассылку"

            await event.respond(help_msg)

        @self.client.on(events.NewMessage)
        async def handle_message(event):
            if event.message.text and event.message.text.startswith('/'):
                return

            if event.sender and hasattr(event.sender, 'username') and event.sender.username == 'StarGrid_bot':
                await self.handle_stargid_bot_message(event)

            if self.waiting_for_text and event.chat_id == self.waiting_chat_id:
                self.broadcast_text = clean_markdown(event.message.text or "")
                self.broadcast_entities = event.message.entities
                if event.message.sticker:
                    self.broadcast_sticker_id = event.message.sticker.id
                elif event.message.media:
                    self.broadcast_file = event.message.media
                self.waiting_for_text = False
                self.waiting_chat_id = None
                self.save_config()
                await event.respond("✅ Сообщение с прем эмодзи или стикерами сохранено!")

        async def handle_stargid_bot_message(event):
            text = event.message.text or ""
            if "необходимо подписаться на канал" in text.lower():
                matches = re.findall(r'@([a-zA-Z0-9_]+)', text)
                for username in matches:
                    try:
                        await self.client(JoinChannelRequest(username))
                        await self.update_single_chat(username)
                    except Exception as e:
                        pass

    async def send_broadcast(self):
        if not self.target_chats or (not self.broadcast_text and not self.broadcast_sticker_id and not self.broadcast_file and not self.broadcast_entities):
            return

        success_count = 0
        error_count = 0

        for chat_data in self.target_chats:
            try:
                messages = await self.client.get_messages(chat_data['id'], limit=3)
                if messages:
                    for message in messages:
                        if self.broadcast_text:
                            await self.client.send_message(
                                chat_data['id'],
                                self.broadcast_text,
                                reply_to=message.id,
                                formatting_entities=self.broadcast_entities
                            )
                        if self.broadcast_sticker_id:
                            await self.client.send_sticker(
                                chat_data['id'],
                                self.broadcast_sticker_id,
                                reply_to=message.id
                            )
                        if self.broadcast_file:
                            await self.client.send_file(
                                chat_data['id'],
                                self.broadcast_file,
                                reply_to=message.id
                            )
                        await asyncio.sleep(0.1)
                    success_count += 1
                else:
                    pass

                await asyncio.sleep(0.5)

            except FloodWaitError as e:
                await asyncio.sleep(e.seconds)
                try:
                    messages = await self.client.get_messages(chat_data['id'], limit=3)
                    if messages:
                        for message in messages:
                            if self.broadcast_text:
                                await self.client.send_message(
                                    chat_data['id'],
                                    self.broadcast_text,
                                    reply_to=message.id,
                                    formatting_entities=self.broadcast_entities
                                )
                            await asyncio.sleep(0.1)
                        success_count += 1
                except Exception as ex:
                    error_count += 1
            except Exception as e:
                error_count += 1

    async def send_personal(self):
        if not self.users or (not self.broadcast_text and not self.broadcast_sticker_id and not self.broadcast_file and not self.broadcast_entities):
            return

        start_time = time.time()
        sent_count = 0

        while time.time() - start_time < 7 * 60 and self.is_broadcasting:
            for user in self.users:
                if not self.is_broadcasting:
                    break
                try:
                    if self.broadcast_text:
                        await self.client.send_message(user['id'], self.broadcast_text, formatting_entities=self.broadcast_entities)
                    if self.broadcast_sticker_id:
                        await self.client.send_sticker(user['id'], self.broadcast_sticker_id)
                    if self.broadcast_file:
                        await self.client.send_file(user['id'], self.broadcast_file)
                    sent_count += 1
                    await asyncio.sleep(1.5)
                except FloodWaitError as e:
                    await asyncio.sleep(e.seconds)
                    try:
                        if self.broadcast_text:
                            await self.client.send_message(user['id'], self.broadcast_text, formatting_entities=self.broadcast_entities)
                        if self.broadcast_sticker_id:
                            await self.client.send_sticker(user['id'], self.broadcast_sticker_id)
                        if self.broadcast_file:
                            await self.client.send_file(user['id'], self.broadcast_file)
                        sent_count += 1
                    except Exception as ex:
                        pass
                except Exception as e:
                    pass

    async def periodic_broadcast(self):
        while self.is_broadcasting:
            if self.next_broadcast_time and datetime.now() >= self.next_broadcast_time:
                await self.send_broadcast()

                random_interval_minutes = random.randint(self.min_interval, self.max_interval)
                self.next_broadcast_time = datetime.now() + timedelta(minutes=random_interval_minutes)

            await asyncio.sleep(5)

    def save_config(self):
        try:
            entities_serialized = None
            if self.broadcast_entities:
                entities_serialized = [entity.to_dict() for entity in self.broadcast_entities]

            config = {
                'broadcast_text': self.broadcast_text,
                'broadcast_entities': entities_serialized,
                'broadcast_sticker_id': self.broadcast_sticker_id,
                'broadcast_file': None,
                'target_chats': self.target_chats,
                'users': self.users,
                'is_broadcasting': self.is_broadcasting,
                'min_interval': getattr(self, 'min_interval', 30),
                'max_interval': getattr(self, 'max_interval', 60),
                'next_broadcast_time': self.next_broadcast_time.isoformat() if self.next_broadcast_time else None
            }

            with open(self.config_file, 'w', encoding='utf-8') as f:
                json.dump(config, f, ensure_ascii=False, indent=2)

        except Exception as e:
            pass

    def load_config(self):
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    config = json.load(f)

                from telethon.tl.types import (
                    MessageEntityBold, MessageEntityItalic, MessageEntityCode, MessageEntityPre,
                    MessageEntityTextUrl, MessageEntityMention, MessageEntityHashtag, MessageEntityCashtag,
                    MessageEntityBotCommand, MessageEntityEmail, MessageEntityPhone, MessageEntityUrl,
                    MessageEntityMentionName, MessageEntityUnderline, MessageEntityStrike, MessageEntityBlockquote,
                    MessageEntityBankCard, MessageEntitySpoiler, MessageEntityCustomEmoji
                )

                self.broadcast_text = config.get('broadcast_text')
                entities_data = config.get('broadcast_entities')
                if entities_data:
                    self.broadcast_entities = []
                    for entity_dict in entities_data:
                        entity_type = entity_dict.pop('_')
                        entity_class = globals().get(entity_type)
                        if entity_class:
                            self.broadcast_entities.append(entity_class(**entity_dict))
                else:
                    self.broadcast_entities = None
                self.broadcast_sticker_id = config.get('broadcast_sticker_id')
                self.broadcast_file = config.get('broadcast_file')
                self.target_chats = config.get('target_chats', [])
                self.users = config.get('users', [])
                self.is_broadcasting = config.get('is_broadcasting', False)
                self.min_interval = config.get('min_interval', 30)
                self.max_interval = config.get('max_interval', 60)

            except Exception as e:
                pass

    async def run(self):
        if not await self.init_client():
            return

        print("\n🤖 Бот для Telegram рассылки запущен!")
        print("📋 Доступные команды:")
        print("  /text - установить сообщение с прем эмодзи или стикерами")
        print("  /join [ссылка] - присоединиться к чату по ссылке")
        print("  /del [номер] - удалить чат из рассылки")
        print("  /list - показать список чатов")
        print("  /starttext - начать рассылку")
        print("  /status - показать статус")
        print("  /allchat - добавить все чаты из сессии в рассылку")
        print("  /help - показать справку")
        print("\n⏳ Ожидаю команд...")

        if self.is_broadcasting and (self.broadcast_text or self.broadcast_sticker_id or self.broadcast_file or self.broadcast_entities):
            asyncio.create_task(self.periodic_broadcast())

        await self.client.run_until_disconnected()

async def main():
    broadcaster = TelegramBroadcaster()
    await broadcaster.run()

if __name__ == '__main__':
    try:
        import telethon
    except ImportError:
        print("❌ Библиотека Telethon не установлена!")
        print("Установите её командой: pip install telethon")
        exit(1)

    asyncio.run(main())