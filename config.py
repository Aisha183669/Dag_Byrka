import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")
DB_PATH = os.getenv("DB_PATH")
ADMIN_IDS = os.getenv("ADMIN_IDS")
CAFE_ADDRESS = os.getenv("CAFE_ADDRESS")
PHOTOS_DIR = os.getenv("PHOTOS_DIR")
CAFE_NAME = os.getenv("CAFE_NAME")