# Discord Music Bot
## Запуск локально
pip install -r requirements.txt
# Windows: winget install Gyan.FFmpeg (нужен ffmpeg!)
set DISCORD_TOKEN=xxx
python bot.py

## Railway (24/7)
1. Залей файлы на GitHub
2. railway.app -> New Project -> Deploy from GitHub
3. Variables -> DISCORD_TOKEN=токен, GUILD_ID=id сервера (необязательно)
4. Deploy, смотри логи: "Бот запущен"
