import logging
import time
import os
from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, NoSuchElementException, WebDriverException
from webdriver_manager.chrome import ChromeDriverManager
from config import (
    LOGIN_URL, USERNAME, PASSWORD, USERNAME_FIELD_ID,
    PASSWORD_FIELD_ID, SUBMIT_BUTTON_ID, CHROME_PROFILE_PATH, LOGGER_NAME
)

# Настройка логирования
logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(name)s] %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
logger = logging.getLogger(LOGGER_NAME)

class AuthWorker:
    def __init__(self):
        self.driver = None
        self.download_dir = os.path.join(os.path.expanduser("~"), "Downloads", "My_Exports")
        if not os.path.exists(self.download_dir):
            os.makedirs(self.download_dir)
            logger.info(f"Создана папка для загрузок: {self.download_dir}")

    def login(self):
        try:
            logger.info("Инициализация браузера Chrome...")
            chrome_options = Options()
            if CHROME_PROFILE_PATH:
                chrome_options.add_argument(f"user-data-dir={CHROME_PROFILE_PATH}")
            chrome_options.add_argument("--start-maximized")
            prefs = {
                "download.default_directory": self.download_dir,
                "download.prompt_for_download": False,
                "download.directory_upgrade": True,
                "safebrowsing.enabled": True
            }
            chrome_options.add_experimental_option("prefs", prefs)
            chrome_options.add_argument('--ignore-certificate-errors')
            chrome_options.add_argument("--headless=new")

            service = Service(ChromeDriverManager().install())
            self.driver = webdriver.Chrome(service=service, options=chrome_options)
            self.driver.get(LOGIN_URL)
            logger.info("Переход на страницу входа.")
            WebDriverWait(self.driver, 20).until(
                EC.presence_of_element_located((By.ID, USERNAME_FIELD_ID))
            )
            logger.info("Страница загружена. Вводим данные.")
            self.driver.find_element(By.ID, USERNAME_FIELD_ID).send_keys(USERNAME)
            self.driver.find_element(By.ID, PASSWORD_FIELD_ID).send_keys(PASSWORD)
            submit_button = self.driver.find_element(By.ID, SUBMIT_BUTTON_ID)
            submit_button.click()
            time.sleep(5)
            if self.driver.current_url != LOGIN_URL:
                logger.info("Авторизация успешна.")
                return True
            else:
                logger.error("Авторизация не удалась. Проверьте логин и пароль.")
                return False
        except (TimeoutException, NoSuchElementException) as e:
            logger.error(f"Ошибка во время авторизации: {e}")
            return False
        except WebDriverException as e:
            logger.error(f"Ошибка веб-драйвера: {e}")
            return False

    def get_driver(self):
        return self.driver

    def cleanup(self):
        if self.driver:
            logger.info("Закрываем браузер.")
            self.driver.quit()
