
import os
import logging
import re
from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ConversationHandler, ContextTypes
from youtube_transcript_api import YouTubeTranscriptApi
import requests

# Загружаем переменные окружения
load_dotenv()

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler("bot.log"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Состояния для ConversationHandler
GET_URL, GET_PROMPT = range(2)

# --- Функции для работы с API ---

def get_transcript(video_url: str) -> str:
    """Получает субтитры из YouTube видео."""
    video_id_match = re.search(r"(?:v=|\/|youtu\.be\/|embed\/)([a-zA-Z0-9_-]{11})", video_url)
    if not video_id_match:
        logger.error(f"Не удалось извлечь ID видео из ссылки: {video_url}")
        return None
    video_id = video_id_match.group(1)

    try:
        # Пытаемся получить сначала русские, потом английские субтитры
        transcript_list = YouTubeTranscriptApi.get_transcript(video_id, languages=['ru', 'en'])
        
        # Соединяем текст из всех сегментов
        full_transcript = " ".join([item['text'] for item in transcript_list])
        return full_transcript

    except Exception as e:
        logger.error(f"Ошибка при получении субтитров для video_id {video_id}: {e}")
        return None

def process_with_deepseek(text: str, prompt: str) -> str:
    """Обрабатывает текст с помощью DeepSeek API."""
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        return "Ошибка: API ключ для DeepSeek не найден."

    try:
        response = requests.post(
            "https://api.deepseek.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": "deepseek-chat",
                "messages": [
                    {"role": "system", "content": "You are a helpful assistant."},
                    {"role": "user", "content": f"Инструкция: {prompt}\n\nТекст для обработки:\n{text}"}
                ]
            }
        )
        response.raise_for_status()
        return response.json()['choices'][0]['message']['content']
    except requests.exceptions.RequestException as e:
        logger.error(f"Ошибка API DeepSeek: {e}")
        return f"Произошла ошибка при обращении к API DeepSeek: {e}"


# --- Функции-обработчики для Telegram ---

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Начало диалога."""
    await update.message.reply_text(
        "Привет! Отправь мне ссылку на видео с YouTube, "
        "и я получу его субтитры. Затем я спрошу, что с ними сделать."
    )
    return GET_URL

async def get_youtube_url(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Получает URL и извлекает субтитры."""
    video_url = update.message.text
    await update.message.reply_text("Получаю субтитры... Это может занять некоторое время.")

    transcript = get_transcript(video_url)

    if transcript:
        context.user_data['transcript'] = transcript
        await update.message.reply_text(
            "Субтитры успешно получены! Теперь напиши, что мне с ними сделать. "
            "Например: 'Сделай краткий пересказ' или 'Выдели основные тезисы'."
        )
        return GET_PROMPT
    else:
        await update.message.reply_text(
            "Не удалось получить субтитры. Убедись, что ссылка верна и для видео есть "
            "русские или английские субтитры. Попробуй еще раз."
        )
        return GET_URL


async def get_user_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Получает промт от пользователя и обрабатывает текст."""
    prompt = update.message.text
    transcript = context.user_data.get('transcript')

    if not transcript:
        await update.message.reply_text("Что-то пошло не так. Пожалуйста, начни сначала, отправив /start.")
        return ConversationHandler.END

    await update.message.reply_text("Обрабатываю текст по вашему запросу... Ожидайте.")

    processed_text = process_with_deepseek(transcript, prompt)

    # Отправка длинных сообщений
    if len(processed_text) > 4096:
        for x in range(0, len(processed_text), 4096):
            await update.message.reply_text(processed_text[x:x+4096])
    else:
        await update.message.reply_text(processed_text)

    await update.message.reply_text("Готово! Хотите обработать еще одно видео? Просто отправьте новую ссылку.")
    context.user_data.clear()
    return GET_URL


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Отменяет текущий диалог."""
    await update.message.reply_text("Действие отменено. Чтобы начать заново, введите /start.")
    context.user_data.clear()
    return ConversationHandler.END


def main() -> None:
    """Запуск бота."""
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        logger.error("TELEGRAM_BOT_TOKEN не найден в .env файле!")
        return

    application = Application.builder().token(token).build()

    conv_handler = ConversationHandler(
        entry_points=[CommandHandler('start', start)],
        states={
            GET_URL: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_youtube_url)],
            GET_PROMPT: [MessageHandler(filters.TEXT & ~filters.COMMAND, get_user_prompt)],
        },
        fallbacks=[CommandHandler('cancel', cancel)],
    )

    application.add_handler(conv_handler)

    logger.info("Бот запускается...")
    application.run_polling()


if __name__ == '__main__':
    main()
