# Ticket Monitor Bot

Асинхронный Telegram-бот для мониторинга наличия билетов в театры Беларуси (РТБД / tce.by).

## Структура проекта

```
ticketMonitor/
├── app/
│   ├── __init__.py
│   ├── bot.py          # Точка входа: Bot, Dispatcher, запуск поллинга
│   ├── config.py       # Конфигурация через pydantic-settings
│   ├── parser.py       # Двухэтапный парсер: афиша (BS4) + seats API (tce.by)
│   ├── monitor.py      # Фоновые asyncio-задачи мониторинга
│   ├── storage.py      # In-memory хранилище задач
│   └── handlers/
│       ├── __init__.py
│       ├── common.py   # Фильтр IsAdmin, FSM-состояния
│       ├── menu.py     # /start, выбор театра/месяца/режима/спектакля
│       └── control.py  # /status, /stop
├── main.py             # Точка запуска
├── .env.example        # Шаблон конфигурации
├── Dockerfile
├── docker-compose.yml
└── requirements.txt
```

## Быстрый старт через Docker Compose

### 1. Подготовка конфигурации

```bash
cd ticketMonitor
cp .env.example .env
```

Откройте `.env` и заполните:

```env
BOT_TOKEN=7123456789:AAH...        # Токен от @BotFather
ADMIN_IDS=123456789                 # Ваш Telegram ID
PARSE_INTERVAL_SEC=60               # Интервал проверки в секундах
LOG_LEVEL=INFO
REQUEST_TIMEOUT_SEC=30
MAX_TASKS=20
```

### 2. Сборка и запуск

```bash
docker compose up -d --build
```

### 3. Просмотр логов

```bash
docker compose logs -f ticket-monitor
```

### 4. Остановка

```bash
docker compose down
```

---

## Локальный запуск (без Docker)

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # заполнить .env
python main.py
```

---

## Команды бота

| Команда   | Описание |
|-----------|----------|
| `/start`  | Запуск сценария настройки мониторинга |
| `/status` | Список активных задач с их ID |
| `/stop`   | Остановка всех или конкретной задачи |

### Сценарий через `/start`

```
/start
 └─ Выбор театра (РТБД, ...)
     └─ Выбор месяца (текущий + 5 вперёд)
         └─ Режим мониторинга
             ├─ Конкретный спектакль  →  выбор из списка → запуск 1 задачи
             └─ Весь месяц            →  запуск задачи на каждый спектакль
```

---

## Как работает парсер

### Этап 1 — Сбор афиши (BeautifulSoup4)

Бот делает GET-запрос к `https://rtbd.by/afisha/?month=YYYY-MM`.  
Из HTML-ответа BS4 извлекает все ссылки вида:

```
https://tce.by/shows.html?base=<BASE_ID>&data=<EVENT_ID>
```

Для каждой ссылки парсит заголовок, дату и время спектакля.

### Этап 2 — Проверка наличия мест (tce.by JSON API)

Каждые `PARSE_INTERVAL_SEC` секунд фоновая задача отправляет:

```
GET https://tce.by/tcews/get_seats.html?base=<BASE_ID>&data=<EVENT_ID>
```

Ответ:
```json
{
  "data": [
    {"id": 1234, "pzone_id": 5, "x": 10, "y": 20, "price": 25.0}
  ],
  "pzone": [
    {"id": 5, "name": "Партер", "price": 25.0}
  ]
}
```

Если `data` не пустой — отправляется уведомление в Telegram.  
После первого уведомления флаг `notified` поднимается, повторный спам исключён.  
Если места снова исчезают — флаг сбрасывается, цикл продолжается.

---

## Формат уведомления

```
📌 Появились билеты

Театр: Республиканский театр белорусской драматургии (РТБД)
Спектакль: Название спектакля
Дата и время: 15.07.2026 в 19:00
Свободных мест: 12 шт.
Диапазон цен: 15 — 35 BYN

Перейти к оформлению
```

---

## Добавление нового театра

В файле `app/parser.py` добавьте запись в словарь `THEATRES`:

```python
THEATRES: Dict[str, Dict[str, str]] = {
    "РТБД": {
        "afisha_url": "https://rtbd.by/afisha/",
        "display_name": "Республиканский театр белорусской драматургии (РТБД)",
    },
    "НАТ": {  # ← новый театр
        "afisha_url": "https://nат.by/afisha/",
        "display_name": "Национальный академический театр",
    },
}
```

Если разметка нового сайта отличается — нужно расширить `_extract_show_meta()`  
в том же файле, добавив нужные CSS-классы в списки `ancestor_classes` / селекторы.

---

## Важные замечания

> **Bot-protection**: `rtbd.by` защищён Cloudflare, `tce.by` — Anubis PoW.  
> Парсер использует реалистичный User-Agent, Referer и cookie jar.  
> При возникновении блокировок увеличьте `PARSE_INTERVAL_SEC`.

> **Не злоупотребляйте**: устанавливайте разумный интервал (≥30 сек),  
> чтобы не создавать нагрузку на серверы театров.
# ticketMonitor
