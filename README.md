# Pricewatch OSS

Self-hosted Telegram bot that tracks an existing hotel booking and notifies the traveller when a comparable refundable offer gets cheaper. It never books, cancels or pays for a reservation.

## What it does

- Accepts booking confirmations as text, PDF or screenshot (local OCR).
- Extracts hotel, dates, guest count, room, board, currency, price and free-cancellation deadline. Asks the user to correct missing details.
- Stores active bookings and price history in SQLite; stops tracking once the cancellation deadline or check-in is reached.
- Supports manual price checks, optional authorized Yandex Travel partner API, and experimental browser checks on supported hotel domains.
- Compares equivalent rates, including meal plan and cancellation terms. Requires operator confirmation of uncertain prices.
- Optional Telegram Mini App for managing bookings and viewing price history.

This release is an independent, self-hosted version. It has no live deployment, database, customer data or production credentials.

## Quick start

Python 3.10+; the Docker image additionally installs Chromium, Poppler and Tesseract (Russian and English).

1. Create a **new** Telegram bot via BotFather. Get your own Telegram numeric administrator ID.
2. Copy the example configuration and fill in your own token and administrator ID locally:

   ```sh
   cp .env.example .env
   mkdir -p data
   chmod 700 data
   chmod 600 .env
   ```

3. Start with Docker Compose (the container runs as UID 1000; ensure the data folder is writable by that UID).

   ```sh
   docker compose up -d --build
   docker compose logs -f
   ```

   Or run locally:

   ```sh
   python -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   python main.py
   ```

   Local PDF/image OCR requires `pdftotext`, `pdftoppm`, and `tesseract` with the `rus` and `eng` language packs. Optional browser checks need Chromium (`playwright install chromium`).

### Example

Send a fictional booking as text (choose future dates when trying it):

```text
Отель: Демо-отель
Адрес: Казань, Условная улица, 1
Номер: Стандарт
Заезд: 20.05.2028
Выезд: 23.05.2028
Гости: 2 взрослых
Питание: без питания
Бесплатная отмена до 18.05.2028
Итого: 24 000 ₽
```

Confirm tracking in the bot. With the default manual connector, an administrator gets a price-check task and can enter a verified comparable offer, e.g. `/price 1 22000`. The traveller gets a notification if the configured thresholds are met.

## Configuration

| Setting | Default | Purpose |
|---|---|---|
| BOT_TOKEN | blank | Your own Telegram bot token |
| ADMIN_IDS | blank | Comma-separated authorized administrator IDs |
| CHECK_EVERY_HOURS | 24 | Price-check frequency |
| MIN_DROP_RUB | 500 | Minimum saving for RUB bookings |
| MIN_DROP_PCT | 3 | Minimum saving as a percentage |
| DEFAULT_CONNECTOR | manual | Operator-verified price checks by default |
| BROWSER_TRUST | 0 | Require admin review for browser results |
| YANDEX_TRAVEL_TOKEN | blank | Optional authorized partner API token |
| LLM_API_KEY | blank | Optional external model; disabled by default |
| LLM_AGENT | 0 | Experimental web interaction disabled by default |
| WEBAPP_URL | blank | Your own HTTPS endpoint for Telegram Mini App |

The optional browser connector is experimental and may not work with sites that restrict automated access. It restricts requests to explicit HTTPS booking domains, uses no anti-bot evasion, and stops on detected access blocks; use manual checks or an authorized API when necessary. Only enable automation where permitted by the provider's terms, and deploy with network isolation. The bot does not take account credentials or complete transactions.

The Mini App uses Telegram's signed initData; the shipped Compose configuration binds its port to loopback. To enable it, provide your own HTTPS reverse proxy, set WEBAPP_URL, and configure the bot in Telegram. No public endpoint is included.

## Privacy and security

Booking confirmations may contain personal data. Use synthetic or redacted data for development, and never commit tokens, database files, booking confirmations, screenshots, logs or customer records. Protect your database, restrict administrator access, and delete records when no longer needed. Local OCR is used by default. Optional external LLM processing sends text after best-effort redaction; **images may be sent unredacted to the model provider**. Enable it only if users have been informed and the data handling is authorized. This is a self-hosted starter, not a security-certified multi-tenant service.

## Tests

```sh
python -m unittest discover -s tests
```

Tests use fictional booking examples, generated test images and mocked responses. They intentionally do not call live booking services, Telegram accounts, or external model APIs.

Contributions are welcome through issues and pull requests. Good first areas: new documented API connectors, international date and currency formats, accessible Mini App UI, and more synthetic test cases. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT for original Pricewatch OSS code. Bundled React and ReactDOM are separately distributed under MIT; notices are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). No affiliation with Telegram or hotel booking services.
