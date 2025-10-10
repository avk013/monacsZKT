import logging
import time
import os
import signal
import sys
import pandas as pd
from datetime import datetime
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException, 
    NoSuchElementException,
    WebDriverException,
    InvalidSessionIdException
)
from config import LOGIN_URL, LOGGER_NAME, CHROME_PROFILE_PATH_ACCESSNOW
from auth import AuthWorker

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.FileHandler("rtm_monitor.log"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(LOGGER_NAME if 'LOGGER_NAME' in globals() else __name__)
logger.setLevel(logging.INFO)


class RealTimeMonitorResilient:
    """
    Устойчивый наблюдатель за гридом с событиями для работы 24/7
    """
    def __init__(self, grid_id: str | None = None):
        self.grid_id = grid_id
        self.download_dir = os.path.join(os.path.expanduser("~"), "Downloads", "My_Exports")
        self.last_row_ids = set()
        self.log_file = os.path.join(self.download_dir, "rtm_log.csv")
        self.state_file = os.path.join(self.download_dir, "rtm_state.txt")
        
        # Параметры устойчивости
        self.max_retries = 3
        self.retry_delay = 5  # секунд
        self.health_check_interval = 60  # проверка здоровья каждые 60 сек
        self.last_health_check = time.time()
        self.last_data_time = time.time()
#####################################################################
        self.max_no_data_time = 300  # 5 минут без данных = проблема
        
        # Счётчики для статистики
        self.total_processed = 0
        self.total_errors = 0
        self.restart_count = 0
        
        # AuthWorker и driver
        self.auth_worker = None
        self.driver = None
        
        # Инициализация
        self._init_log_file()
        self._load_state()
        
        # Обработка сигналов для graceful shutdown
        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)

    def _signal_handler(self, signum, frame):
        """Обработчик сигналов для корректного завершения"""
        logger.info(f"Получен сигнал {signum}. Завершение работы...")
        self._save_state()
        self.cleanup()
        sys.exit(0)

    def _init_log_file(self):
        """Создаём CSV только если его ещё нет."""
        if not os.path.exists(self.download_dir):
            os.makedirs(self.download_dir, exist_ok=True)
            logger.info(f"Создана папка для логов: {self.download_dir}")
        
        if not os.path.exists(self.log_file):
            columns = ["date_time", "id_num", "name", "direction"]
            pd.DataFrame(columns=columns).to_csv(self.log_file, index=False, encoding="utf-8")
            logger.info(f"Создан новый лог-файл: {self.log_file}")
        else:
            logger.info(f"Используется существующий лог-файл: {self.log_file}")

    def _save_state(self):
        """Сохраняет состояние для восстановления после перезапуска"""
        try:
            state = {
                'last_row_ids': list(self.last_row_ids),
                'total_processed': self.total_processed,
                'total_errors': self.total_errors,
                'restart_count': self.restart_count,
                'timestamp': datetime.now().isoformat()
            }
            with open(self.state_file, 'w') as f:
                import json
                json.dump(state, f, indent=2)
            logger.debug("Состояние сохранено")
        except Exception as e:
            logger.error(f"Ошибка сохранения состояния: {e}")

    def _load_state(self):
        """Загружает сохранённое состояние"""
        try:
            if os.path.exists(self.state_file):
                with open(self.state_file, 'r') as f:
                    import json
                    state = json.load(f)
                    self.last_row_ids = set(state.get('last_row_ids', []))
                    self.total_processed = state.get('total_processed', 0)
                    self.total_errors = state.get('total_errors', 0)
                    self.restart_count = state.get('restart_count', 0)
                    logger.info(f"Состояние загружено: обработано={self.total_processed}, ошибок={self.total_errors}")
        except Exception as e:
            logger.error(f"Ошибка загрузки состояния: {e}")

    def init_browser_and_login(self):
        """Инициализирует браузер и выполняет вход с retry логикой"""
        for attempt in range(self.max_retries):
            try:
                logger.info(f"Попытка входа {attempt + 1}/{self.max_retries}")
                
                # Закрываем старое соединение если есть
                if self.auth_worker:
                    try:
                        self.auth_worker.cleanup()
                    except:
                        pass
                
                # ВАЖНО: сбрасываем grid_id при каждом перезапуске
                self.grid_id = None
                
                # Создаём новый AuthWorker
                self.auth_worker = AuthWorker()
                
                # Пытаемся войти
                if self.auth_worker.login():
                    logger.info("✓ Авторизация успешна")
                    time.sleep(10)  # Ждём загрузки таблицы
                    
                    self.driver = self.auth_worker.get_driver()
                    if not self.driver:
                        raise Exception("AuthWorker вернул пустой драйвер")
                    
                    # Проверяем что грид доступен и получаем новый grid_id
                    if self.find_grid_id(timeout=30):
                        self.restart_count += 1
                        self.last_data_time = time.time()
                        logger.info(f"✓ Система готова к работе (перезапуск #{self.restart_count}, grid_id={self.grid_id})")
                        return True
                    else:
                        raise Exception("Не удалось найти grid после входа")
                else:
                    logger.warning(f"✗ Попытка входа {attempt + 1} не удалась")
                
            except Exception as e:
                logger.error(f"✗ Ошибка при инициализации (попытка {attempt + 1}): {e}")
                self.total_errors += 1
            
            if attempt < self.max_retries - 1:
                wait_time = self.retry_delay * (2 ** attempt)  # Экспоненциальная задержка
                logger.info(f"Ожидание {wait_time} сек до следующей попытки...")
                time.sleep(wait_time)
        
        logger.error("✗ Не удалось инициализировать систему после всех попыток")
        return False

    def find_grid_id(self, timeout: int = 30) -> bool:
        """Ищем элемент грида по классу и читаем его id."""
        if self.grid_id:
            logger.debug(f"Используется заданный grid_id: {self.grid_id}")
            return True
        
        try:
            logger.info("Поиск таблицы мониторинга...")
            grid = WebDriverWait(self.driver, timeout).until(
                EC.presence_of_element_located((By.CLASS_NAME, "gridbox_dhx_web"))
            )
            grid_id = grid.get_attribute("id")
            
            if grid_id:
                self.grid_id = grid_id
                logger.info(f"✓ Найден ID таблицы: {self.grid_id}")
                return True
            else:
                logger.error("Найден элемент грида, но id пустой")
                return False
                
        except TimeoutException:
            logger.error("Таблица не найдена (timeout)")
            return False
        except Exception as e:
            logger.error(f"Ошибка при поиске grid: {e}")
            return False

    def check_health(self) -> bool:
        """Проверяет здоровье системы"""
        try:
            # Проверяем что driver жив
            if not self.driver:
                logger.warning("Driver не инициализирован")
                return False
            
            # Проверяем сессию
            try:
                self.driver.current_url
            except (InvalidSessionIdException, WebDriverException):
                logger.warning("Сессия драйвера невалидна")
                return False
            
            # Проверяем что грид доступен
            try:
                WebDriverWait(self.driver, 5).until(
                    EC.presence_of_element_located((By.ID, self.grid_id))
                )
            except TimeoutException:
                logger.warning("Grid не найден на странице")
                return False
            
            # Проверяем что данные приходят
#            time_since_data = time.time() - self.last_data_time
#            if time_since_data > self.max_no_data_time:
#                logger.warning(f"Данные не приходили {int(time_since_data)} сек")
#                return False
            
            return True
            
        except Exception as e:
            logger.error(f"Ошибка проверки здоровья: {e}")
            return False

    def _parse_pin_name(self, pin_name: str):
        """Парсит pinName: "9743(Alex Lex)" -> id_num="9743", name="Alex Lex" """
        pin_name = pin_name.strip()
        
        if "(" in pin_name and ")" in pin_name:
            parts = pin_name.split("(")
            id_num = parts[0].strip()
            name = parts[1].split(")")[0].strip()
            return id_num, name
        else:
            return pin_name, ""

    def _parse_direction(self, reader_name: str):
        """Определяет направление из readerName"""
        if not reader_name:
            return "Неизвестно"
        
        reader_name = reader_name.strip()
        
        if "Вход" in reader_name:
            return "Вход"
        elif "Выход" in reader_name:
            return "Выход"
        else:
            return reader_name

    def extract_new_rows(self) -> int:
        """Извлекает новые строки и добавляет в CSV."""
        try:
            # Всегда проверяем grid_id перед извлечением данных
            if not self.grid_id:
                logger.warning("grid_id не установлен, ищем...")
                if not self.find_grid_id(timeout=10):
                    logger.error("Не удалось найти grid_id")
                    return 0
            
            # Проверяем что элемент существует на странице
            try:
                WebDriverWait(self.driver, 10).until(
                    EC.presence_of_element_located((By.ID, self.grid_id))
                )
            except TimeoutException:
                logger.warning(f"Grid с ID={self.grid_id} не найден, возможно изменился")
                # Пытаемся найти новый grid_id
                self.grid_id = None
                if not self.find_grid_id(timeout=10):
                    logger.error("Не удалось найти новый grid_id")
                    return 0
            
            rows_data = self.driver.execute_script(
                """
                var grid = ZKUI.Grid.get(arguments[0]).grid;
                if (!grid) {
                    return null;
                }
                var rows = [];
                grid.forEachRow(function(id) {
                    var row = { rowId: id };
                    grid.forEachCell(id, function(cell, index) {
                        try {
                            row[grid.getColumnId(index)] = cell.getValue();
                        } catch (e) {
                            row[grid.getColumnId(index)] = '';
                        }
                    });
                    rows.push(row);
                });
                return rows;
                """, self.grid_id
            )
            
            # Проверяем что получили валидные данные
            if rows_data is None:
                logger.warning(f"ZKUI.Grid.get вернул null для ID={self.grid_id}")
                # Grid ID изменился, нужно найти новый
                self.grid_id = None
                return 0
            
            if not isinstance(rows_data, list) or len(rows_data) == 0:
                return 0
            
            new_rows = [row for row in rows_data if row.get("rowId") not in self.last_row_ids]
            
            if not new_rows:
                return 0
            
            parsed_rows = []
            processed_ids = []
            
            for row in new_rows:
                row_id = row.get("rowId", "")
                event_time = row.get("eventTime", "")
                pin_name = row.get("pinName", "")
                reader_name = row.get("readerName", "")
                
                if not event_time or not pin_name:
                    continue
                
                try:
                    datetime.strptime(event_time.strip(), '%Y-%m-%d %H:%M:%S')
                except ValueError:
                    continue
                
                id_num, name = self._parse_pin_name(pin_name)
                direction = self._parse_direction(reader_name)
                
                parsed_rows.append({
                    "date_time": event_time.strip(),
                    "id_num": id_num,
                    "name": name,
                    "direction": direction
                })
                processed_ids.append(row_id)
            
            if parsed_rows:
                self._log_to_file(parsed_rows)
                self.last_row_ids.update(processed_ids)
                self.total_processed += len(parsed_rows)
                self.last_data_time = time.time()
                logger.info(f"✓ Записано {len(parsed_rows)} событий (всего: {self.total_processed})")
                return len(parsed_rows)
            
            return 0
            
        except Exception as e:
            logger.error(f"Ошибка извлечения данных: {e}")
            self.total_errors += 1
            # Сбрасываем grid_id чтобы при следующей итерации искать заново
            self.grid_id = None
            return 0

    def _log_to_file(self, rows: list):
        """Добавляет новые строки в CSV в режиме append."""
        try:
            df = pd.DataFrame(rows)
            df.to_csv(self.log_file, mode="a", header=False, index=False, encoding="utf-8")
        except Exception as e:
            logger.error(f"Ошибка записи в лог: {e}")

    def save_screenshot(self, reason: str = "error"):
        """Сохранить скриншот для отладки."""
        try:
            if self.driver:
                screenshot_path = os.path.join(
                    self.download_dir, 
                    f"screenshot_{reason}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
                )
                self.driver.save_screenshot(screenshot_path)
                logger.info(f"Скриншот сохранен: {screenshot_path}")
        except Exception as e:
            logger.error(f"Ошибка сохранения скриншота: {e}")

    def monitor_loop(self, interval: int = 5):
        """Основной цикл мониторинга с авто-восстановлением"""
        logger.info("="*60)
        logger.info("Запуск устойчивого мониторинга 24/7")
        logger.info(f"Интервал проверки: {interval} сек")
        logger.info(f"Health check: каждые {self.health_check_interval} сек")
        logger.info("="*60)
        
        while True:
            try:
                # Проверка здоровья системы
                current_time = time.time()
                if current_time - self.last_health_check > self.health_check_interval:
                    logger.debug("Проверка здоровья системы...")
                    if not self.check_health():
                        logger.warning("⚠ Система нездорова, требуется перезапуск")
                        self.save_screenshot("health_check_failed")
                        
                        if not self.init_browser_and_login():
                            logger.error("Критическая ошибка: не удалось восстановить систему")
                            time.sleep(60)  # Ждём минуту перед следующей попыткой
                            continue
                    
                    self.last_health_check = current_time
                    self._save_state()  # Сохраняем состояние при каждой проверке здоровья
                
                # Извлекаем данные
                self.extract_new_rows()
                
                # Пауза между итерациями
                time.sleep(interval)
                
            except KeyboardInterrupt:
                logger.info("Получен сигнал прерывания")
                break
            except Exception as e:
                logger.error(f"Критическая ошибка в основном цикле: {e}")
                self.total_errors += 1
                self.save_screenshot("critical_error")
                
                # Пытаемся восстановиться
                logger.info("Попытка восстановления после критической ошибки...")
                if not self.init_browser_and_login():
                    logger.error("Не удалось восстановиться, ожидание 60 сек...")
                    time.sleep(60)
        
        self._save_state()
        self.cleanup()
        logger.info("Мониторинг завершен")

    def cleanup(self):
        """Очистка ресурсов"""
        logger.info("Очистка ресурсов...")
        if self.auth_worker:
            try:
                self.auth_worker.cleanup()
            except Exception as e:
                logger.error(f"Ошибка при cleanup: {e}")
        logger.info("Очистка завершена")


def main():
    """Точка входа для запуска мониторинга"""
    monitor = RealTimeMonitorResilient()
    
    # Первоначальная инициализация
    if not monitor.init_browser_and_login():
        logger.error("Не удалось инициализировать систему. Выход.")
        sys.exit(1)
    
    # Запускаем мониторинг
    try:
        monitor.monitor_loop(interval=5)
    except Exception as e:
        logger.error(f"Фатальная ошибка: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
