"""Settings for the browser fights: always a throwaway database, never db.sqlite3 or the live one."""
import os

os.environ.setdefault('SECRET_KEY', 'only-for-the-browser-fights')
os.environ['DEBUG'] = 'True'
os.environ['CORS_ALLOWED_ORIGINS'] = 'http://localhost:3000'
os.environ['ALLOWED_HOSTS'] = 'localhost,127.0.0.1'

from dnd_backend.settings import *  # noqa: E402, F403
from dnd_backend.settings import BASE_DIR  # noqa: E402

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': BASE_DIR / 'e2e' / '.fights.sqlite3',
        'OPTIONS': {'timeout': 20},
    }
}
