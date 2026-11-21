# JDB にログインし、生徒属性の S列=生徒番号・T列=担当講師・AD列=男女 を記入する。
# 起動: .\.venv311\Scripts\python.exe fill_teachers_from_jdb.py
# 参照: Desktop/rpa の生徒リスト追記・アンケートURL（ログイン・検索・授業一覧）
#
# モード:
#   1. 該当月全生徒入力 … 指定月の授業履歴で、シート上の全生徒を入力（埋まっていても上書き）
#   2. 追記             … 追記月を確認 → 空欄がある生徒だけ絞ってから検索・追記（埋まっている列は触らない）
#
# 流れ:
#   1. モードを選ぶ
#   2. 授業履歴の年月を確認する
#   3. 対象生徒を決める（全生徒 or 空欄ありだけ）→ その後に検索開始
#   4. RPAシートのアカウント B3/C3 で JDB ログイン → 検索・記入
#
# オプション: --mode all|append / --ym 2025/3 / --limit N

from __future__ import annotations

import argparse
import re
import sys
import time
import traceback
from collections import OrderedDict
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from google.oauth2.service_account import Credentials
from selenium import webdriver
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

ROOT = Path(__file__).resolve().parent
RPA_DIR = Path(r"C:\Users\doctor\Desktop\rpa")
if str(RPA_DIR) not in sys.path:
    sys.path.insert(0, str(RPA_DIR))

from sheet_config import load_spreadsheet_id  # noqa: E402

from koma.google_sheet import credentials_path, sheet_id  # noqa: E402

SCOPE = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]
JDB_HOME = "https://jukendoctor.site/index.php"
SURVEY_TABLE = '//*[@id="page-content"]/div[3]/div[2]/table/tbody'
GENDER_XPATH = '//*[@id="page-content"]/section/div/div[3]/div[1]/span[4]'
SUBJECTS = ("算数", "国語", "理科", "社会", "英語")
ATTR_SHEET = "生徒属性"
SURVEY_SHEET = "生徒アンケート"
ACCOUNT_SHEET = "アカウント"
CODE_HEADER = "生徒番号"
TEACHER_HEADER = "担当講師"
GENDER_HEADER = "男女"
CODE_COL = 19  # S
TEACHER_COL = 20  # T
GENDER_COL = 30  # AD


def say(msg: str) -> None:
    print(msg, flush=True)


def pause_exit(message: str = "Enter を押すと終了します...") -> None:
    try:
        input(message)
    except Exception:
        pass


def norm_key(text: str) -> str:
    return re.sub(r"[\s\u3000]+", "", text or "")


def sheet_person_name(text: str) -> str:
    """氏名の区切りを全角スペース1つにそろえる。"""
    return re.sub(r"[\s\u3000]+", "\u3000", (text or "").strip())


def _split_positions(length: int) -> list[int]:
    """姓と名の切れ目候補。真ん中から外側へ（4文字なら 2 → 1 → 3）。"""
    if length <= 1:
        return []
    mid = length // 2
    positions: list[int] = []
    seen: set[int] = set()
    for offset in range(length):
        candidates = (mid,) if offset == 0 else (mid - offset, mid + offset)
        for pos in candidates:
            if 1 <= pos < length and pos not in seen:
                seen.add(pos)
                positions.append(pos)
    return positions


def name_search_queries(raw: str) -> list[str]:
    """JDB検索用の名前候補。見つからないとき全角空きを挟んだ形も試す。"""
    text = (raw or "").strip()
    queries: list[str] = []

    def add(value: str) -> None:
        value = (value or "").strip()
        if value and value not in queries:
            queries.append(value)

    add(text)
    add(re.sub(r"[\s\u3000]+", "\u3000", text))
    add(re.sub(r"[\s\u3000]+", " ", text))
    compact = norm_key(text)
    add(compact)
    # 分割は真ん中優先。先に全角空き、だめなら半角。
    for index in _split_positions(len(compact)):
        add(compact[:index] + "\u3000" + compact[index:])
        add(compact[:index] + " " + compact[index:])
    return queries


def gspread_client():
    path = credentials_path()
    if path is None:
        raise FileNotFoundError("credentials.json が koma-kumi 直下にありません")
    credentials = Credentials.from_service_account_file(str(path), scopes=SCOPE)
    import gspread

    return gspread.authorize(credentials)


def build_driver() -> webdriver.Chrome:
    options = webdriver.ChromeOptions()
    options.add_argument("--disable-backgrounding-occluded-windows")
    options.add_argument("--disable-renderer-backgrounding")
    options.add_argument("--start-maximized")
    options.add_experimental_option("excludeSwitches", ["enable-logging"])
    options.add_argument("--log-level=3")
    driver = webdriver.Chrome(options=options)
    driver.set_page_load_timeout(90)
    driver.set_script_timeout(30)
    return driver


def load_jdb_login(wb) -> tuple[str, str]:
    ws = wb.worksheet(ACCOUNT_SHEET)
    user = (ws.acell("B3").value or "").strip()
    password = (ws.acell("C3").value or "").strip()
    if not user or not password:
        raise ValueError("アカウント!B3/C3 に JDB のユーザー名/PW がありません")
    return user, password


def login_jdb(driver: webdriver.Chrome, user: str, password: str) -> None:
    driver.get(JDB_HOME)
    time.sleep(1)
    driver.find_element(By.ID, "id").send_keys(user)
    driver.find_element(By.ID, "password").send_keys(password)
    time.sleep(0.5)
    driver.find_element(
        By.XPATH, '//*[@id="page-content"]/div/div/div/form/div[4]/button'
    ).click()
    WebDriverWait(driver, 30).until(EC.presence_of_element_located((By.ID, "top-search")))
    time.sleep(0.5)


def header_map(rows: list[list[str]]) -> dict[str, int]:
    if not rows:
        return {}
    return {
        str(cell).strip(): index
        for index, cell in enumerate(rows[0])
        if str(cell or "").strip()
    }


def load_survey_hashes(ws) -> dict[str, set[str]]:
    """正規化氏名 → 生徒アンケート hash（B列）の集合。"""
    rows = ws.get_all_values()
    headers = header_map(rows)
    name_i = headers.get("student_name")
    hash_i = headers.get("hash", 1)
    if name_i is None:
        raise RuntimeError("生徒アンケートに student_name 列がありません")
    found: dict[str, set[str]] = {}
    for row in rows[1:]:
        if name_i >= len(row):
            continue
        name = norm_key(row[name_i])
        if not name:
            continue
        raw_hash = (row[hash_i] if hash_i < len(row) else "").strip()
        if not raw_hash:
            continue
        found.setdefault(name, set()).add(raw_hash)
    return found


def load_attr_targets(ws, *, mode: str) -> list[dict]:
    """mode=all は全生徒、mode=append は空欄がある生徒だけ。"""
    rows = ws.get_all_values()
    headers = header_map(rows)
    name_i = headers.get("生徒名", 1)
    code_i = headers.get(CODE_HEADER, CODE_COL - 1)
    teacher_i = headers.get(TEACHER_HEADER, TEACHER_COL - 1)
    gender_i = headers.get(GENDER_HEADER, GENDER_COL - 1)
    # 見出しが別名でも担当講師列を拾う
    if TEACHER_HEADER not in headers:
        for alias in ("現状の担当講師", "現状担当講師"):
            if alias in headers:
                teacher_i = headers[alias]
                break
    full = mode == "all"
    targets = []
    for row_no, row in enumerate(rows[1:], start=2):
        raw_name = (row[name_i] if name_i < len(row) else "").strip()
        if not raw_name or norm_key(raw_name) == "デフォルト":
            continue
        current_teachers = (row[teacher_i] if teacher_i < len(row) else "").strip()
        current_gender = (row[gender_i] if gender_i < len(row) else "").strip()
        current_code = (row[code_i] if code_i < len(row) else "").strip()
        if full:
            need_teachers = True
            need_gender = True
            need_scode = True
        else:
            need_teachers = not current_teachers
            need_gender = not current_gender
            need_scode = not current_code
            if not need_teachers and not need_gender and not need_scode:
                continue
        targets.append(
            {
                "row_no": row_no,
                "name": raw_name,
                "scode": current_code,
                "code_col": code_i + 1,
                "teacher_col": teacher_i + 1,
                "gender_col": gender_i + 1,
                "need_scode": need_scode,
                "need_teachers": need_teachers,
                "need_gender": need_gender,
            }
        )
    return targets


def parse_year_month(raw: str) -> tuple[int, int] | None:
    """2025/3・2025-03・2025年3月 などを (年, 月) に。"""
    text = (raw or "").strip().translate(str.maketrans("０１２３４５６７８９／－", "0123456789/-"))
    text = text.replace("年", "/").replace("月", "").replace("日", "")
    text = re.sub(r"\s+", "", text)
    if not text:
        return None
    match = re.fullmatch(r"(\d{4})[/.-](\d{1,2})", text)
    if not match:
        match = re.fullmatch(r"(\d{4})(\d{2})", text)
    if not match:
        return None
    year, month = int(match.group(1)), int(match.group(2))
    if year < 2000 or month < 1 or month > 12:
        return None
    return year, month


def format_ym(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def ask_mode() -> str:
    """1=該当月全生徒入力 / 2=追記。"""
    while True:
        try:
            raw = input("モードは？（1: 該当月全生徒入力 / 2: 追記）: ").strip()
        except EOFError:
            return "append"
        key = re.sub(r"[\s\u3000]+", "", raw)
        if key in {"1", "全", "全生徒", "全生徒入力", "all"}:
            return "all"
        if key in {"2", "追", "追記", "append"}:
            return "append"
        say("1 か 2 で選んでください。")


def ask_lesson_month(
    *,
    default: tuple[int, int] | None = None,
    mode: str = "append",
) -> tuple[int, int]:
    today = date.today()
    fallback = default or (today.year, today.month)
    hint = f"{fallback[0]}/{fallback[1]}"
    if mode == "all":
        prompt = f"該当月の授業履歴は？（例: 2025/3、空欄なら {hint}）: "
    else:
        prompt = f"追記に使う授業履歴の年月は？（例: 2025/3、空欄なら {hint}）: "
    while True:
        try:
            raw = input(prompt).strip()
        except EOFError:
            return fallback
        if not raw:
            return fallback
        parsed = parse_year_month(raw)
        if parsed is not None:
            return parsed
        say("年と月が読めません。2025/3 や 2025-03 の形で入力してください。")


def ensure_attr_headers(ws) -> None:
    """S/T/AD 見出しが空なら生徒番号・担当講師・男女を書く。"""
    header = ws.row_values(1)
    while len(header) < GENDER_COL:
        header.append("")
    updates = []
    if not str(header[CODE_COL - 1] if len(header) >= CODE_COL else "").strip():
        updates.append({"range": "S1", "values": [[CODE_HEADER]]})
    if not str(header[TEACHER_COL - 1] if len(header) >= TEACHER_COL else "").strip():
        updates.append({"range": "T1", "values": [[TEACHER_HEADER]]})
    if not str(header[GENDER_COL - 1] if len(header) >= GENDER_COL else "").strip():
        updates.append({"range": "AD1", "values": [[GENDER_HEADER]]})
    if updates:
        ws.batch_update(updates, value_input_option="USER_ENTERED")


def safe_click(driver: webdriver.Chrome, el) -> None:
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
    time.sleep(0.15)
    try:
        el.click()
    except Exception:
        driver.execute_script("arguments[0].click();", el)


def _search_box(driver: webdriver.Chrome, wait: WebDriverWait):
    try:
        wait.until(EC.presence_of_element_located((By.ID, "top-search")))
    except TimeoutException:
        driver.get(JDB_HOME)
        wait.until(EC.presence_of_element_located((By.ID, "top-search")))
    box = driver.find_element(By.ID, "top-search")
    box.click()
    box.send_keys(Keys.CONTROL, "a")
    box.send_keys(Keys.BACKSPACE)
    return box


def search_result_rows(driver: webdriver.Chrome) -> list:
    return driver.find_elements(By.XPATH, '//*[@id="App"]/div/div[2]/table/tbody/tr')


# ヒットなしはすぐ次へ。ヒット時だけ少し待つ。
SEARCH_MISS_SECONDS = 1.2


def open_search(driver: webdriver.Chrome, wait: WebDriverWait, query: str) -> list:
    box = _search_box(driver, wait)
    box.send_keys(query)
    box.send_keys(Keys.ENTER)
    deadline = time.time() + SEARCH_MISS_SECONDS
    while time.time() < deadline:
        rows = search_result_rows(driver)
        if rows:
            time.sleep(0.15)
            return search_result_rows(driver)
        time.sleep(0.12)
    return []


def row_scode(tr) -> str:
    try:
        return (tr.find_element(By.XPATH, "./th/a").text or "").strip()
    except Exception:
        return ""


def row_name(tr) -> str:
    cells = tr.find_elements(By.XPATH, "./td")
    if not cells:
        return (tr.text or "").strip()
    return (cells[0].text or "").strip()


def click_result_row(driver: webdriver.Chrome, tr) -> None:
    try:
        link = tr.find_element(By.XPATH, "./th/a")
    except Exception:
        link = tr
    safe_click(driver, link)
    time.sleep(1)


def extract_hashes_from_page(driver: webdriver.Chrome) -> set[str]:
    """生徒ページ下部アンケートなどから hash らしき値を集める。"""
    found: set[str] = set()
    html = driver.page_source or ""
    for match in re.finditer(r"[?&]hash=([0-9a-zA-Z_-]{6,})", html):
        found.add(match.group(1))
    for match in re.finditer(r"/hash/([0-9a-zA-Z_-]{6,})", html):
        found.add(match.group(1))
    try:
        links = driver.find_elements(By.XPATH, f"{SURVEY_TABLE}//a")
    except Exception:
        links = []
    for link in links:
        href = (link.get_attribute("href") or "").strip()
        text = (link.text or "").strip()
        for raw in (href, text):
            if not raw:
                continue
            parsed = urlparse(raw)
            qs = parse_qs(parsed.query)
            for key in ("hash", "h"):
                for value in qs.get(key, []):
                    if value:
                        found.add(value.strip())
            for match in re.finditer(r"[0-9a-fA-F]{8,}", raw):
                found.add(match.group(0))
    # テーブル全体のテキストにも hash が載ることがある
    try:
        table = driver.find_element(By.XPATH, SURVEY_TABLE)
        blob = table.text or ""
        for match in re.finditer(r"[0-9a-zA-Z_-]{8,}", blob):
            token = match.group(0)
            if any(ch.isdigit() for ch in token) and any(ch.isalpha() for ch in token):
                found.add(token)
    except Exception:
        pass
    return found


def page_scode(driver: webdriver.Chrome) -> str:
    url = driver.current_url or ""
    match = re.search(r"scode=(\d+)", url)
    if match:
        return match.group(1)
    for link in driver.find_elements(By.CSS_SELECTOR, "a[href*='scode=']"):
        href = link.get_attribute("href") or ""
        found = re.search(r"scode=(\d+)", href)
        if found:
            return found.group(1)
    return ""


def hashes_match(page_hashes: set[str], expected: set[str]) -> bool:
    if not expected or not page_hashes:
        return False
    for want in expected:
        if want in page_hashes:
            return True
        for got in page_hashes:
            if want and (want in got or got in want):
                return True
    return False


def find_student_by_hash(
    driver: webdriver.Chrome,
    wait: WebDriverWait,
    name: str,
    expected_hashes: set[str],
) -> tuple[str, str]:
    """名前ゆれで検索し、生徒番号を返す。

    hash があるときはアンケート hash で本人確認する。
    hash がなくても属性の氏名で候補を特定できれば進める。
    """
    tried_scodes: set[str] = set()
    last_error = "検索結果なし"
    want_name = norm_key(name)
    for query in name_search_queries(name):
        say(f"  検索: {query!r}")
        rows = open_search(driver, wait, query)
        if not rows:
            last_error = f"「{query}」の結果なし"
            continue
        # 行を開くたびに検索結果ページを離れるので、scode 一覧を先に控える
        candidates: list[tuple[str, str]] = []
        for tr in rows:
            scode = row_scode(tr)
            label = row_name(tr) or scode
            if scode and scode in tried_scodes:
                continue
            candidates.append((scode, label))
        # hash なしのときは同名候補を優先する
        if not expected_hashes:
            exact = [(scode, label) for scode, label in candidates if norm_key(label) == want_name]
            if len(exact) == 1:
                candidates = exact
            elif len(exact) > 1:
                last_error = f"同名が複数います（hashなし）: {name}"
                continue
        for scode, label in candidates:
            if scode and scode in tried_scodes:
                continue
            if scode:
                tried_scodes.add(scode)
            say(f"  候補を開く: {label} ({scode or '番号なし'})")
            rows = open_search(driver, wait, query)
            target = None
            for tr in rows:
                if scode and row_scode(tr) == scode:
                    target = tr
                    break
                if not scode and norm_key(row_name(tr)) == norm_key(label):
                    target = tr
                    break
            if target is None:
                last_error = f"候補再取得失敗 ({label})"
                continue
            click_result_row(driver, target)
            if expected_hashes:
                page_hashes = extract_hashes_from_page(driver)
                if hashes_match(page_hashes, expected_hashes):
                    code = scode or page_scode(driver)
                    if not code:
                        raise RuntimeError("hash は一致しましたが生徒番号が読めません")
                    return code, query
                last_error = f"hash不一致 ({label})"
            else:
                if norm_key(label) != want_name and len(candidates) > 1:
                    last_error = f"氏名不一致 ({label})"
                    driver.get(JDB_HOME)
                    wait.until(EC.presence_of_element_located((By.ID, "top-search")))
                    continue
                code = scode or page_scode(driver)
                if not code:
                    raise RuntimeError("氏名は一致しましたが生徒番号が読めません")
                say(f"  hashなしのため氏名で採用: {label}")
                return code, query
            # 次候補へ戻るときだけホームへ。ヒットなしの次クエリは検索欄をそのまま使う。
            driver.get(JDB_HOME)
            wait.until(EC.presence_of_element_located((By.ID, "top-search")))
    raise RuntimeError(last_error)


def _tab_label(driver: webdriver.Chrome, el) -> str:
    raw = driver.execute_script("return arguments[0].textContent;", el) or ""
    return re.sub(r"[\s\u3000]+", "", raw)


def open_lesson_list(driver: webdriver.Chrome) -> None:
    wait = WebDriverWait(driver, 20)
    wait.until(EC.presence_of_element_located((By.ID, "listTab")))
    time.sleep(0.3)
    tab = None
    for el in driver.find_elements(By.CSS_SELECTOR, "#listTab > li > a"):
        if "授業一覧" in _tab_label(driver, el):
            tab = el
            break
    if tab is None:
        tab = wait.until(EC.element_to_be_clickable((By.XPATH, '//*[@id="listTab"]/li[2]/a')))
    safe_click(driver, tab)
    time.sleep(1)
    wait.until(EC.visibility_of_element_located((By.ID, "salesTable")))


def read_sales_snapshot(driver: webdriver.Chrome) -> dict:
    return driver.execute_script(
        r"""
        const loading = (document.body.innerText || '').includes('データ取得中');
        const table = document.querySelector('#salesTable');
        if (!table) return {loading: true, headers: [], rows: [], ym: ''};
        const text = (el) => (el && el.innerText || '').replace(/\s+/g, ' ').trim();
        const headRows = [...table.querySelectorAll('thead tr')];
        const headRow = headRows.length ? headRows[headRows.length - 1] : null;
        const headers = headRow ? [...headRow.querySelectorAll('th, td')].map((th) => text(th)) : [];
        const rows = [...table.querySelectorAll('tbody tr')].map((tr) =>
          [...tr.cells].map((td) => text(td))
        );
        const ymEl = document.querySelector('#disp_ym');
        return {loading: !!loading, headers: headers, rows: rows, ym: ymEl ? (ymEl.value || '') : ''};
        """
    )


def wait_sales_snapshot(driver: webdriver.Chrome) -> dict:
    deadline = time.time() + 20
    last = {"loading": True, "headers": [], "rows": [], "ym": ""}
    while time.time() < deadline:
        last = read_sales_snapshot(driver) or last
        if not last.get("loading") and driver.find_elements(By.ID, "salesTable"):
            return last
        time.sleep(0.4)
    return last


def ym_matches(raw: str, year: int, month: int) -> bool:
    parsed = parse_year_month(raw or "")
    return parsed == (year, month)


def set_lesson_month(driver: webdriver.Chrome, year: int, month: int) -> str:
    """授業一覧の #disp_ym を指定年月にし、読み込み完了まで待つ。"""
    want = format_ym(year, month)
    alts = [want, f"{year}-{month}", f"{year}/{month:02d}", f"{year}/{month}"]
    result = driver.execute_script(
        r"""
        const wants = arguments[0];
        const el = document.querySelector('#disp_ym');
        if (!el) return {ok: false, reason: 'no #disp_ym'};
        const options = el.tagName === 'SELECT'
          ? [...el.options].map((o) => ({value: o.value, text: o.textContent}))
          : [];
        let chosen = '';
        if (options.length) {
          for (const want of wants) {
            const hit = options.find((o) =>
              o.value === want ||
              o.value.replace(/^0+/, '') === want.replace(/^0+/, '') ||
              (o.text || '').includes(want) ||
              (o.text || '').replace(/\s+/g, '') === want.replace('-', '年') + '月'
            );
            if (hit) { chosen = hit.value; break; }
          }
          if (!chosen) {
            // 2025-03 / 2025年3月 などのゆるい一致
            const y = wants[0].slice(0, 4);
            const m = String(parseInt(wants[0].slice(5), 10));
            const hit = options.find((o) => {
              const blob = `${o.value} ${o.text || ''}`;
              return blob.includes(y) && (blob.includes(`-${m.padStart(2,'0')}`) || blob.includes(`-${m}`) || blob.includes(`${m}月`));
            });
            if (hit) chosen = hit.value;
          }
          if (!chosen) return {ok: false, reason: 'option missing', options: options.map((o) => o.value)};
          el.value = chosen;
        } else {
          chosen = wants[0];
          el.value = chosen;
        }
        el.dispatchEvent(new Event('input', {bubbles: true}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
        if (typeof jQuery !== 'undefined') {
          try { jQuery(el).val(chosen).trigger('change'); } catch (e) {}
        }
        return {ok: true, value: el.value || chosen};
        """,
        alts,
    )
    if not result or not result.get("ok"):
        reason = (result or {}).get("reason", "不明")
        options = (result or {}).get("options") or []
        detail = f"（候補: {', '.join(map(str, options[:12]))}）" if options else ""
        raise RuntimeError(f"授業一覧の年月を {want} にできません: {reason}{detail}")
    deadline = time.time() + 20
    last = {"ym": "", "loading": True, "headers": [], "rows": []}
    nudged = False
    while time.time() < deadline:
        last = wait_sales_snapshot(driver)
        if ym_matches(str(last.get("ym") or ""), year, month) and not last.get("loading"):
            return str(last.get("ym") or want)
        if not nudged and time.time() > deadline - 15:
            nudged = True
            driver.execute_script(
                """
                const el = document.querySelector('#disp_ym');
                if (!el) return;
                el.dispatchEvent(new Event('change', {bubbles: true}));
                """
            )
        time.sleep(0.35)
    raise RuntimeError(
        f"授業一覧が {want} になりません（いま: {last.get('ym') or '不明'}）"
    )


def _header_index(headers: list[str], names: tuple[str, ...], fallback: int) -> int:
    for index, header in enumerate(headers):
        compact = re.sub(r"[\s\u3000]+", "", header or "")
        if any(name in compact for name in names):
            return index
    return fallback


def normalize_form(raw: str, course: str = "") -> str:
    text = (raw or "").strip()
    blob = f"{text} {course}"
    if "海外" in blob:
        return "海外生"
    if "オンライン" in blob or text.upper() in {"OL", "ＯＬ"} or "ＯＬ" in text:
        return "OL"
    if "対面" in blob or text:
        return "対面" if "対面" in blob or not text else text
    if "オンライン" in course:
        return "OL"
    return "対面"


def normalize_subject(raw: str) -> str:
    """既知科目だけ返す。数学は算数。見出し行の「教科」「科目」などは空。"""
    text = re.sub(r"[\s\u3000]+", "", raw or "")
    if text in {"", "科目", "教科"}:
        return ""
    if "数学" in text:
        return "算数"
    for subject in SUBJECTS:
        if subject in text:
            return subject
    if text == "英" or text.startswith("英"):
        return "英語"
    return ""


def normalize_gender(raw: str) -> str:
    """JDBの男女表記をシート用に直す。男性→男 / 女性→女。"""
    text = re.sub(r"[\s\u3000]+", "", raw or "")
    if "男" in text:
        return "男"
    if "女" in text:
        return "女"
    return ""


def page_gender(driver: webdriver.Chrome) -> str:
    try:
        raw = (driver.find_element(By.XPATH, GENDER_XPATH).text or "").strip()
    except Exception:
        return ""
    return normalize_gender(raw)


def skip_assignment_course(course: str) -> bool:
    """少人数・集団・体験は個別担当に数えない。"""
    text = course or ""
    if "少人数" in text or "集団" in text:
        return True
    if "体験授業" in text:
        return True
    return False


def collect_teacher_assignments(snapshot: dict) -> list[tuple[str, str, str, str]]:
    """個別の (科目, 講師, 形態, 校舎)。該当なしなら空。"""
    headers = snapshot.get("headers") or []
    rows = snapshot.get("rows") or []
    school_i = _header_index(headers, ("校舎",), 6)
    teacher_i = _header_index(headers, ("講師",), 7)
    course_i = _header_index(headers, ("コース",), 8)
    subject_i = _header_index(headers, ("科目", "教科"), 9)
    status_i = _header_index(headers, ("状態", "ステータス"), 10)
    form_i = _header_index(headers, ("形式", "形態"), -1)
    ordered: "OrderedDict[tuple[str, str, str, str], None]" = OrderedDict()
    for row in rows:
        def cell(index: int) -> str:
            if index < 0 or index >= len(row):
                return ""
            return (row[index] or "").strip()

        status = cell(status_i)
        if "キャンセル" in status:
            continue
        course = cell(course_i)
        if skip_assignment_course(course):
            continue
        subject = normalize_subject(cell(subject_i)) or normalize_subject(course)
        teacher_raw = cell(teacher_i)
        if not teacher_raw or teacher_raw in {"講師", "先生"}:
            continue
        teacher = sheet_person_name(teacher_raw)
        if not subject or not teacher:
            continue
        school = cell(school_i)
        if school in {"校舎", "教室"}:
            school = ""
        form = normalize_form(cell(form_i), course)
        if form == "OL":
            # OL は校舎を書かない（例に合わせる）
            key = (subject, teacher, form, school if school and "オンライン" not in school else "")
        else:
            key = (subject, teacher, form, school)
        ordered.setdefault(key, None)
    return list(ordered.keys())


def format_assignments(items: list[tuple[str, str, str, str]]) -> str:
    """算数:山田　太郎 対面 代々木校,吉岡　英慈 OL　国語:森　鉄之助 対面 四谷校。無ければ空文字。"""
    if not items:
        return ""
    by_subject: OrderedDict[str, list[str]] = OrderedDict()
    for subject in SUBJECTS:
        by_subject[subject] = []
    for subject, teacher, form, school in items:
        if subject not in by_subject:
            continue
        parts = [teacher, form]
        if school:
            parts.append(school)
        label = " ".join(parts)
        if label not in by_subject[subject]:
            by_subject[subject].append(label)
    chunks: list[str] = []
    for subject, labels in by_subject.items():
        if not labels:
            continue
        chunks.append(f"{subject}:" + ",".join(labels))
    return "\u3000".join(chunks)


def open_student_by_scode(driver: webdriver.Chrome, scode: str) -> None:
    driver.get(f"https://jukendoctor.site/studentd.php?scode={scode}")
    WebDriverWait(driver, 20).until(EC.presence_of_element_located((By.ID, "listTab")))
    time.sleep(0.5)


def process_student(
    driver: webdriver.Chrome,
    wait: WebDriverWait,
    name: str,
    expected_hashes: set[str],
    *,
    year: int,
    month: int,
    existing_scode: str = "",
    need_teachers: bool = True,
    need_gender: bool = True,
) -> tuple[str, str, str]:
    if existing_scode:
        scode = existing_scode.strip()
        say(f"  既存の生徒番号を使用: {scode}")
        open_student_by_scode(driver, scode)
    else:
        scode, used_query = find_student_by_hash(driver, wait, name, expected_hashes)
        say(f"  一致: 生徒番号 {scode}（検索語 {used_query!r}）")
        open_student_by_scode(driver, scode)
    gender = ""
    if need_gender:
        gender = page_gender(driver)
        if gender:
            say(f"  男女: {gender}")
        else:
            say("  男女: 取得できず")
    if not need_teachers:
        return scode, "", gender
    open_lesson_list(driver)
    ym = set_lesson_month(driver, year, month)
    say(f"  授業一覧月: {ym}")
    snapshot = wait_sales_snapshot(driver)
    assignments = collect_teacher_assignments(snapshot)
    text = format_assignments(assignments)
    if not text:
        say("  この月に授業なし → T列は空欄のまま")
        return scode, "", gender
    say(f"  担当: {text}")
    return scode, text, gender


def cell_update(row_no: int, col: int, value: str) -> dict:
    import gspread

    return {
        "range": gspread.utils.rowcol_to_a1(row_no, col),
        "values": [[value]],
    }


def parse_mode(raw: str) -> str | None:
    key = re.sub(r"[\s\u3000]+", "", (raw or "").strip().lower())
    if key in {"1", "all", "全", "全生徒", "全生徒入力"}:
        return "all"
    if key in {"2", "append", "追", "追記"}:
        return "append"
    return None


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="JDBから生徒属性の担当講師・男女を記入")
    parser.add_argument(
        "--mode",
        default="",
        help="all=該当月全生徒入力 / append=追記。省略時は起動時に質問",
    )
    parser.add_argument("--ym", default="", help="授業履歴の年月（例: 2025/3）。省略時は起動時に質問")
    parser.add_argument(
        "--force",
        action="store_true",
        help="（互換）該当月全生徒入力と同じ。--mode all を推奨",
    )
    parser.add_argument("--limit", type=int, default=0, help="処理件数の上限")
    parser.add_argument("--name", default="", help="特定の生徒名だけ処理")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.mode:
        mode = parse_mode(args.mode)
        if mode is None:
            say(f"--mode の値が読めません: {args.mode}（all か append）")
            pause_exit()
            return 1
    elif args.force:
        mode = "all"
    else:
        mode = ask_mode()
    mode_label = "該当月全生徒入力" if mode == "all" else "追記"
    say(f"モード: {mode_label}")

    if args.ym:
        parsed = parse_year_month(args.ym)
        if parsed is None:
            say(f"--ym の値が読めません: {args.ym}")
            pause_exit()
            return 1
        year, month = parsed
    else:
        year, month = ask_lesson_month(mode=mode)
    say(f"授業履歴: {year}年{month}月")

    gc = gspread_client()
    koma_wb = gc.open_by_key(sheet_id())
    rpa_id = load_spreadsheet_id(str(RPA_DIR), quiet=True)
    rpa_wb = gc.open_by_key(rpa_id)
    user, password = load_jdb_login(rpa_wb)

    survey_ws = koma_wb.worksheet(SURVEY_SHEET)
    attr_ws = koma_wb.worksheet(ATTR_SHEET)
    ensure_attr_headers(attr_ws)
    hashes = load_survey_hashes(survey_ws)
    say("対象生徒をシートから絞っています…")
    targets = load_attr_targets(attr_ws, mode=mode)
    if args.name:
        want = norm_key(args.name)
        targets = [item for item in targets if norm_key(item["name"]) == want]
    if args.limit > 0:
        targets = targets[: args.limit]

    say(f"コマ組みシート: {sheet_id()}")
    say(f"RPAシート: {rpa_id}")
    if mode == "all":
        say(f"対象（全生徒）: {len(targets)}人 / アンケートhash: {sum(len(v) for v in hashes.values())}件")
    else:
        say(f"対象（空欄あり）: {len(targets)}人 / アンケートhash: {sum(len(v) for v in hashes.values())}件")
    say(f"ログイン: {user}")
    if not targets:
        if mode == "all":
            say("記入対象の生徒がいません")
        else:
            say("記入対象の生徒がいません（S/T/AD がすべて埋まっている行は追記モードでは飛ばします）")
        pause_exit()
        return 0
    say("検索を開始します")

    driver = None
    ok_teachers = 0
    ok_gender = 0
    missed: list[str] = []
    updates: list[dict] = []
    try:
        driver = build_driver()
        wait = WebDriverWait(driver, 20)
        login_jdb(driver, user, password)
        for item in targets:
            name = item["name"]
            key = norm_key(name)
            expected = hashes.get(key, set())
            say(f"処理: 行{item['row_no']} {name}")
            if not expected and not item.get("scode"):
                say("  生徒アンケートに hash なし → 属性の氏名で検索します")
            try:
                scode, teachers, gender = process_student(
                    driver,
                    wait,
                    name,
                    expected,
                    year=year,
                    month=month,
                    existing_scode=str(item.get("scode") or ""),
                    need_teachers=bool(item.get("need_teachers", True)),
                    need_gender=bool(item.get("need_gender", True)),
                )
                # 空欄の列だけ書く。埋まっている列は上書きしない
                if item.get("need_scode", True) and scode:
                    updates.append(cell_update(item["row_no"], item["code_col"], scode))
                if item.get("need_teachers", True):
                    if teachers:
                        updates.append(cell_update(item["row_no"], item["teacher_col"], teachers))
                        ok_teachers += 1
                    else:
                        say("  T列は空欄のまま残します")
                        missed.append(f"行{item['row_no']} {name}: {year}年{month}月の授業なし")
                if item.get("need_gender", True):
                    if gender:
                        updates.append(cell_update(item["row_no"], item["gender_col"], gender))
                        ok_gender += 1
                    else:
                        say("  AD列は空欄のまま残します")
                        missed.append(f"行{item['row_no']} {name}: 男女が取得できません")
            except Exception as exc:
                say(f"  空欄のまま: {exc}")
                missed.append(f"行{item['row_no']} {name}: {exc}")
                try:
                    driver.get(JDB_HOME)
                    time.sleep(1)
                except Exception:
                    pass
        if updates:
            attr_ws.batch_update(updates, value_input_option="USER_ENTERED")
        say()
        say(f"T列記入 {ok_teachers}件 / AD列記入 {ok_gender}件 / 空欄のまま {len(missed)}件")
        for line in missed:
            say(f"  {line}")
        return 0
    except Exception:
        traceback.print_exc()
        return 1
    finally:
        pause_exit("Enter を押すとブラウザを閉じて終了します...")
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        pause_exit()
        raise SystemExit(1)
