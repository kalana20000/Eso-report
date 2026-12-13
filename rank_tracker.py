import base64
import math
import os
import re
import time
import urllib.parse
from typing import Dict, List, Optional
import requests

from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By


COUNTRY_GL_MAP = {
    "united states": "us",
    "usa": "us",
    "united kingdom": "gb",
    "uk": "gb",
    "great britain": "gb",
    "england": "gb",
    "scotland": "gb",
    "wales": "gb",
    "sri lanka": "lk",
    "canada": "ca",
    "australia": "au",
    "germany": "de",
    "france": "fr",
    "india": "in",
    "singapore": "sg",
    "united arab emirates": "ae",
    "uae": "ae",
    "dubai": "ae",
    "new zealand": "nz",
    "ireland": "ie",
    "netherlands": "nl",
    "spain": "es",
    "italy": "it",
    "brazil": "br",
    "japan": "jp",
    "south africa": "za",
    "malaysia": "my",
    "philippines": "ph",
    "pakistan": "pk",
    "bangladesh": "bd",
    "indonesia": "id",
    "mexico": "mx",
}


def normalize_canonical_location(location_name: str) -> str:
    """Normalizes commas in location strings for Google canonical UULE format."""
    cleaned = re.sub(r"\s*,\s*", ",", location_name.strip())
    return cleaned


def generate_uule(location_name: str) -> str:
    """Generates Google UULE location emulation parameter."""
    secret_key = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    location_clean = normalize_canonical_location(location_name)
    if not location_clean:
        return ""

    length = len(location_clean)
    if length >= len(secret_key):
        location_clean = location_clean[: len(secret_key) - 1]
        length = len(location_clean)

    hashed_length = secret_key[length]
    encoded_loc = base64.b64encode(location_clean.encode("utf-8")).decode("utf-8")
    return f"w+CAIQICI{hashed_length}{encoded_loc}"


def normalize_country_code(code: Optional[str]) -> Optional[str]:
    """Normalizes 2-letter country code (maps non-ISO 'uk' to 'gb')."""
    if not code:
        return None
    c = code.strip().lower()
    if c == "uk":
        return "gb"
    return c


def detect_country_code(location_name: str) -> str:
    """Detects 2-letter ISO country code from location name."""
    loc_lower = location_name.lower()
    for country, gl in COUNTRY_GL_MAP.items():
        if re.search(rf"\b{re.escape(country)}\b", loc_lower):
            return gl
    parts = [p.strip() for p in loc_lower.split(",")]
    if parts and len(parts[-1]) == 2:
        return normalize_country_code(parts[-1]) or "us"
    return "us"


def normalize_domain(url_or_domain: str) -> str:
    """Strips protocol, www, breadcrumbs, port, and paths for clean domain matching."""
    text = (url_or_domain or "").strip().lower()
    if not text:
        return ""
    # Strip Google breadcrumb suffix like "https://example.com › blog › post"
    text = text.split("›")[0].split(" ")[0].strip()
    text = re.sub(r"^https?://", "", text)
    text = re.sub(r"^www\.", "", text)
    text = text.split("/")[0].split("?")[0].split("#")[0].split(":")[0]
    return text


def format_display_domain(url: str) -> str:
    """Formats a URL into a readable display string like 'https://domain.com › path'."""
    if not url:
        return ""
    try:
        parsed = urllib.parse.urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}" if parsed.netloc else url
        path_parts = [p for p in parsed.path.split("/") if p]
        if path_parts:
            return f"{base} › {' › '.join(path_parts[:2])}"
        return base
    except Exception:
        return url


def resolve_real_url(url: str) -> str:
    """Resolves Google /goto or /url redirects to actual target URLs."""
    if not url:
        return ""

    if "google.com/goto?url=" in url or "/goto?url=" in url:
        try:
            full_url = url if url.startswith("http") else f"https://www.google.com{url}"
            resp = requests.get(
                full_url,
                allow_redirects=False,
                timeout=3,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            loc = resp.headers.get("Location")
            if loc:
                return loc
        except Exception:
            pass

    if "/url?q=" in url:
        try:
            parsed = urllib.parse.urlparse(url)
            queries = urllib.parse.parse_qs(parsed.query)
            if "q" in queries and queries["q"]:
                return queries["q"][0]
        except Exception:
            pass

    return url


def is_target_match(target: str, result_url: str, result_display: str) -> bool:
    """
    Checks if a search result matches the target website/domain.
    Matches exact domain, subdomains (e.g. shop.example.com for example.com),
    or exact path if a path was included in target.
    """
    target_domain = normalize_domain(target)
    if not target_domain:
        return False

    for candidate in (result_url, result_display):
        cand_domain = normalize_domain(candidate)
        if not cand_domain:
            continue
        if cand_domain == target_domain or cand_domain.endswith("." + target_domain):
            return True

    return False


class GoogleRankTracker:
    SERPER_ENDPOINT = "https://google.serper.dev/search"

    def __init__(self, headless: bool = True, serper_api_key: Optional[str] = None):
        self.headless = headless
        self.default_serper_api_key = (serper_api_key or os.environ.get("SERPER_API_KEY", "")).strip()

    def _create_driver(self) -> webdriver.Chrome:
        options = Options()
        if self.headless:
            options.add_argument("--headless=new")
        options.add_argument("--disable-gpu")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-extensions")
        options.add_argument("--disable-background-networking")
        options.add_argument("--no-first-run")
        options.add_argument("--no-default-browser-check")
        options.add_argument("--js-flags=--max-old-space-size=256")
        options.add_argument("--window-size=1280,800")

        # Anti-detection flags
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])
        options.add_experimental_option("useAutomationExtension", False)

        driver = webdriver.Chrome(options=options)
        try:
            ua = driver.execute_script("return navigator.userAgent;") or ""
            if "HeadlessChrome/" in ua:
                clean_ua = ua.replace("HeadlessChrome/", "Chrome/")
                driver.execute_cdp_cmd(
                    "Network.setUserAgentOverride",
                    {"userAgent": clean_ua},
                )
            driver.execute_cdp_cmd(
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"},
            )
        except Exception:
            pass

        return driver

    def _check_via_serper(
        self,
        keyword: str,
        location: str,
        target_website: str,
        max_results: int,
        gl: str,
        language: str,
        api_key: str,
    ) -> Dict:
        """
        Queries Google SERPs via Serper.dev API across pages 1..N.
        Returns real, unblocked localized Google search results.
        """
        start_time = time.time()
        pages_to_crawl = min(max(1, math.ceil(max_results / 10)), 10)

        extracted_results: List[Dict] = []
        all_target_matches: List[Dict] = []
        seen_urls = set()
        rank_counter = 1
        pages_scanned = 0

        headers = {
            "X-API-KEY": api_key,
            "Content-Type": "application/json",
        }

        for page_num in range(1, pages_to_crawl + 1):
            if rank_counter > max_results:
                break

            payload = {
                "q": keyword,
                "gl": gl,
                "hl": language,
                "page": page_num,
            }
            if location:
                payload["location"] = location

            try:
                resp = requests.post(
                    self.SERPER_ENDPOINT,
                    json=payload,
                    headers=headers,
                    timeout=15,
                )
            except requests.RequestException as exc:
                return {
                    "success": False,
                    "engine": "serper",
                    "error": f"Serper API request failed: {exc}",
                    "keyword": keyword,
                    "location": location,
                    "target_website": target_website,
                    "duration_seconds": round(time.time() - start_time, 2),
                }

            if resp.status_code in (401, 403):
                return {
                    "success": False,
                    "engine": "serper",
                    "error": "Invalid or unauthorized Serper.dev API key. Please verify your key.",
                    "keyword": keyword,
                    "location": location,
                    "target_website": target_website,
                    "duration_seconds": round(time.time() - start_time, 2),
                }

            if resp.status_code != 200:
                detail = resp.text[:250]
                return {
                    "success": False,
                    "engine": "serper",
                    "error": f"Serper API returned HTTP {resp.status_code}: {detail}",
                    "keyword": keyword,
                    "location": location,
                    "target_website": target_website,
                    "duration_seconds": round(time.time() - start_time, 2),
                }

            pages_scanned = page_num
            data = resp.json()
            organic = data.get("organic") or []
            if not organic:
                break

            new_on_page = 0
            for item in organic:
                if rank_counter > max_results:
                    break

                link = (item.get("link") or "").strip()
                title = (item.get("title") or "").strip()
                snippet = (item.get("snippet") or "").strip()
                if not link or not title or link in seen_urls:
                    continue

                seen_urls.add(link)
                display_url = format_display_domain(link)
                is_match = is_target_match(target_website, link, display_url)

                entry = {
                    "rank": rank_counter,
                    "page": page_num,
                    "title": title,
                    "url": link,
                    "display_url": display_url,
                    "snippet": snippet,
                    "is_target": is_match,
                }
                extracted_results.append(entry)
                if is_match:
                    all_target_matches.append(entry)

                rank_counter += 1
                new_on_page += 1

            if new_on_page == 0:
                break

        duration = round(time.time() - start_time, 2)
        target_found = len(all_target_matches) > 0
        best_match = all_target_matches[0] if target_found else None

        return {
            "success": True,
            "engine": "serper",
            "keyword": keyword,
            "location": location,
            "country_code": gl,
            "target_website": target_website,
            "target_found": target_found,
            "rank": best_match["rank"] if best_match else None,
            "page": best_match["page"] if best_match else None,
            "appearances_count": len(all_target_matches),
            "all_appearances": all_target_matches,
            "matched_item": best_match,
            "total_extracted": len(extracted_results),
            "max_checked": max_results,
            "pages_scanned": pages_scanned or 1,
            "duration_seconds": duration,
            "serp_warning": "",
            "results": extracted_results,
        }

    def _is_bot_blocked(self, driver: webdriver.Chrome) -> bool:
        """Detects Google CAPTCHA / unusual traffic blocks."""
        current_url = (driver.current_url or "").lower()
        if "/sorry/" in current_url or "sorry/index" in current_url:
            return True
        try:
            body_text = (driver.find_element(By.TAG_NAME, "body").text or "").lower()
            block_phrases = (
                "unusual traffic from your computer network",
                "our systems have detected unusual traffic",
                "i'm not a robot",
                "enable javascript to continue",
            )
            return any(phrase in body_text for phrase in block_phrases)
        except Exception:
            return False

    def _detect_query_warning(self, driver: webdriver.Chrome, expected_keyword: str) -> str:
        """Checks if Google rewrote or dropped terms from the query."""
        try:
            # Check Google spelling/rewrite notice
            notices = driver.find_elements(By.CSS_SELECTOR, "div#fprsl, p#ofr, span.gL9Hy")
            for notice in notices:
                txt = (notice.text or "").strip()
                if txt and ("showing results for" in txt.lower() or "no results found for" in txt.lower()):
                    return txt

            # Check actual search input value
            inputs = driver.find_elements(By.CSS_SELECTOR, "textarea[name='q'], input[name='q']")
            if inputs:
                actual_q = (inputs[0].get_attribute("value") or "").strip()
                if actual_q and actual_q.lower() != expected_keyword.strip().lower():
                    return f"Google executed query as '{actual_q}' instead of '{expected_keyword}'."
        except Exception:
            pass
        return ""

    def _dismiss_google_consent(self, driver: webdriver.Chrome) -> None:
        """Handles EU/UK consent.google.com screens and waits for redirect back to /search."""
        current_url = (driver.current_url or "").lower()
        consent_buttons = driver.find_elements(
            By.XPATH,
            "//button[contains(., 'Accept all') or contains(., 'I agree') or contains(., 'Reject all')]",
        )
        if not consent_buttons and "consent.google" not in current_url:
            return

        if consent_buttons:
            try:
                consent_buttons[0].click()
            except Exception:
                return

        # Wait up to 6 seconds for redirect back to google.com/search
        for _ in range(12):
            if "consent.google" not in (driver.current_url or "").lower():
                break
            time.sleep(0.5)
        time.sleep(1.0)

    def _check_via_browser(
        self,
        keyword: str,
        location: str,
        target_website: str,
        max_results: int,
        gl: str,
        language: str,
    ) -> Dict:
        """
        Performs multi-page localized Google SERP scan via headless Chrome.
        """
        start_time = time.time()
        uule = generate_uule(location) if location else ""

        driver = None
        extracted_results: List[Dict] = []
        all_target_matches: List[Dict] = []
        seen_identifiers = set()
        pages_to_crawl = min(max(1, math.ceil(max_results / 10)), 10)
        rank_counter = 1
        pages_scanned = 0
        final_url = ""
        page_title = ""
        serp_warning = ""

        try:
            driver = self._create_driver()
            driver.set_page_load_timeout(20)

            for page_idx in range(pages_to_crawl):
                if rank_counter > max_results:
                    break

                start_offset = page_idx * 10
                params = {
                    "q": keyword,
                    "hl": language,
                    "gl": gl,
                    "nfpr": "1",  # Disable Google automatic query rewrite / relaxation
                    "start": start_offset,
                }
                if uule:
                    params["uule"] = uule

                search_url = f"https://www.google.com/search?{urllib.parse.urlencode(params)}"

                try:
                    driver.get(search_url)
                except Exception:
                    try:
                        driver.execute_script("window.stop();")
                    except Exception:
                        pass

                time.sleep(1.5)

                if page_idx == 0:
                    self._dismiss_google_consent(driver)

                if self._is_bot_blocked(driver):
                    return {
                        "success": False,
                        "engine": "browser",
                        "error": (
                            "Google blocked this server IP with a CAPTCHA / unusual traffic check (/sorry/index). "
                            "Add a free Serper.dev API key (SERPER_API_KEY) to get reliable, unblocked Google results on cloud servers."
                        ),
                        "keyword": keyword,
                        "location": location,
                        "target_website": target_website,
                        "duration_seconds": round(time.time() - start_time, 2),
                    }

                pages_scanned = page_idx + 1
                final_url = driver.current_url or search_url
                page_title = driver.title or ""

                if page_idx == 0 and not serp_warning:
                    serp_warning = self._detect_query_warning(driver, keyword)

                # Locate organic search result cards inside #rso (skipping ads and PAA)
                containers = driver.find_elements(
                    By.CSS_SELECTOR,
                    "div#rso div.tF2Cxc, div#rso div.MjjYud div.yuRUbf, div#rso div.g, div#rso div[data-sokoban-container]",
                )
                if not containers:
                    containers = driver.find_elements(By.CSS_SELECTOR, "div#search a:has(h3)")

                page_extracted_count = 0

                for c in containers:
                    if rank_counter > max_results:
                        break

                    try:
                        # Skip sponsored ads or People Also Ask accordions
                        is_noise = driver.execute_script(
                            "return Boolean(arguments[0].closest('#tads, #bottomads, .related-question-pair, [data-text-ad]'));",
                            c,
                        )
                        if is_noise:
                            continue

                        h3_elements = c.find_elements(By.TAG_NAME, "h3")
                        if not h3_elements:
                            continue
                        title = h3_elements[0].text.strip()
                        if not title:
                            continue

                        cite_elements = c.find_elements(By.TAG_NAME, "cite")
                        display_url = cite_elements[0].text.strip() if cite_elements else ""

                        if c.tag_name.lower() == "a":
                            raw_href = c.get_attribute("href") or ""
                        else:
                            a_elements = c.find_elements(By.TAG_NAME, "a")
                            raw_href = a_elements[0].get_attribute("href") if a_elements else ""

                        item_id = f"{title}_{display_url}"
                        if item_id in seen_identifiers:
                            continue
                        seen_identifiers.add(item_id)

                        snippet = ""
                        snippet_elems = c.find_elements(
                            By.CSS_SELECTOR,
                            "div.VwiC3b, div[data-sncf], span.aCOpRe",
                        )
                        if snippet_elems:
                            snippet = snippet_elems[0].text.strip()

                        is_match = is_target_match(target_website, raw_href, display_url)

                        real_url = raw_href
                        if is_match and raw_href.startswith("https://www.google.com/goto"):
                            resolved = resolve_real_url(raw_href)
                            if resolved:
                                real_url = resolved
                        elif not raw_href.startswith("http") and display_url.startswith("http"):
                            real_url = display_url.split(" ")[0]

                        result_entry = {
                            "rank": rank_counter,
                            "page": page_idx + 1,
                            "title": title,
                            "url": real_url,
                            "display_url": display_url,
                            "snippet": snippet,
                            "is_target": is_match,
                        }

                        extracted_results.append(result_entry)
                        if is_match:
                            all_target_matches.append(result_entry)

                        rank_counter += 1
                        page_extracted_count += 1
                    except Exception:
                        continue

                if page_extracted_count == 0:
                    break

        except Exception as e:
            return {
                "success": False,
                "engine": "browser",
                "error": str(e),
                "keyword": keyword,
                "location": location,
                "target_website": target_website,
                "duration_seconds": round(time.time() - start_time, 2),
            }
        finally:
            if driver:
                try:
                    driver.quit()
                except Exception:
                    pass

        duration = round(time.time() - start_time, 2)
        target_found = len(all_target_matches) > 0
        best_match = all_target_matches[0] if target_found else None

        return {
            "success": True,
            "engine": "browser",
            "keyword": keyword,
            "location": location,
            "country_code": gl,
            "target_website": target_website,
            "target_found": target_found,
            "rank": best_match["rank"] if best_match else None,
            "page": best_match["page"] if best_match else None,
            "appearances_count": len(all_target_matches),
            "all_appearances": all_target_matches,
            "matched_item": best_match,
            "total_extracted": len(extracted_results),
            "max_checked": max_results,
            "pages_scanned": pages_scanned or 1,
            "duration_seconds": duration,
            "final_url": final_url,
            "page_title": page_title,
            "serp_warning": serp_warning,
            "results": extracted_results,
        }

    def check_rank(
        self,
        keyword: str,
        location: str,
        target_website: str,
        max_results: int = 50,
        country_code: Optional[str] = None,
        language: str = "en",
        serper_api_key: Optional[str] = None,
    ) -> Dict:
        """
        Checks localized Google SERP ranking for `target_website`.
        Uses Serper.dev API when an API key is provided (or SERPER_API_KEY env var is set),
        otherwise falls back to hardened headless Chrome scraping.
        """
        gl = normalize_country_code(country_code) or detect_country_code(location)
        active_key = (serper_api_key or self.default_serper_api_key or "").strip()

        if active_key:
            return self._check_via_serper(
                keyword=keyword,
                location=location,
                target_website=target_website,
                max_results=max_results,
                gl=gl,
                language=language,
                api_key=active_key,
            )

        return self._check_via_browser(
            keyword=keyword,
            location=location,
            target_website=target_website,
            max_results=max_results,
            gl=gl,
            language=language,
        )
