#!/usr/bin/env python3
"""
Web crawler using Browserless.io BrowserQL API for persistently protected sites.
Handles Cloudflare, advanced bot detection, CAPTCHAs, and TLS fingerprinting.

Requires BROWSERLESSIO_API_KEY environment variable.

Features:
- Built-in stealth mode (bypasses TLS/JA3 fingerprinting)
- Human-like behavior (mouse movements, delays)
- Session persistence for multi-page crawling
- Automatic CAPTCHA/Turnstile handling
"""

import requests
import json
import os
import re
import sys
import tempfile
import time
import random
from urllib.parse import urljoin, urlparse

# Configuration (argv is read in main() so importing the module has no
# side effects beyond resolving the opt-in session path).
BASE_URL = "https://example.com"
MAX_DEPTH = 1
OUTPUT_FILE = "crawled-content.md"

API_KEY = os.environ.get('BROWSERLESSIO_API_KEY')

# The token travels in the Authorization header, never in the URL query string,
# so it cannot be captured by proxy logs, HTTP error text or request traces.
BROWSERLESS_URL = "https://production-sfo.browserless.io/browserql"
BROWSERLESS_FUNCTION_URL = "https://production-sfo.browserless.io/function"
REDACTED = "<redacted>"


def _state_dir():
    """User-private state directory for the saved browser session."""
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state"
    )
    return os.path.join(base, "browserless-crawler")


DEFAULT_SESSION_FILE = os.path.join(_state_dir(), "session.json")
# Session files hold authenticated cookies. Persistence is opt-in: either set
# BROWSERLESS_SESSION_SAVE=1 or pass an explicit session path as the 4th argument.
_EXPLICIT_SESSION_ARG = sys.argv[4] if len(sys.argv) > 4 and sys.argv[4] else None
SESSION_FILE = (
    os.environ.get("BROWSERLESS_SESSION_FILE")
    or _EXPLICIT_SESSION_ARG
    or DEFAULT_SESSION_FILE
)


def session_saving_enabled():
    """True only when the user explicitly opted in to persisting cookies."""
    if _EXPLICIT_SESSION_ARG:
        return True
    return os.environ.get("BROWSERLESS_SESSION_SAVE", "").strip().lower() in {
        "1", "true", "yes", "on"
    }


def redact_secrets(text):
    """Strip the Browserless token (and any token= query value) from text."""
    if text is None:
        return None
    redacted = str(text)
    if API_KEY:
        redacted = redacted.replace(API_KEY, REDACTED)
    # Defence in depth: also catch a rotated or unrelated token echoed in an error.
    return re.sub(r'(?i)(token=)[^\s&\'\"]+', r'\1' + REDACTED, redacted)


def browserless_headers(content_type="application/json"):
    """Request headers carrying the API token out of band."""
    return {
        'Content-Type': content_type,
        'Authorization': f'Bearer {API_KEY}',
    }


def normalize_url(url, base=BASE_URL):
    """Normalize URL for consistent comparison."""
    if not url.startswith('http'):
        url = urljoin(base, url)
    url = url.split('#')[0].split('?')[0].rstrip('/')
    return url


def is_internal(url):
    """Check if URL belongs to the target domain."""
    parsed = urlparse(url)
    base_parsed = urlparse(BASE_URL)
    return parsed.netloc == base_parsed.netloc or parsed.netloc == ''


def is_valid_page(url):
    """Check if URL is a crawlable page."""
    excluded = ('.pdf', '.jpg', '.jpeg', '.png', '.gif', '.zip', '.doc', '.docx',
                '.mp3', '.mp4', '.avi', '.mov', '.css', '.js', '.svg', '.ico')
    return not url.lower().endswith(excluded)


def safe_js_url_literal(url):
    """Validate a crawl URL and return a JavaScript string literal holding it.

    Crawl targets are untrusted: they include `href` values extracted from
    crawled pages and redirect targets. They must never be interpolated into
    JavaScript source, so each URL is validated here and then encoded with
    json.dumps (JSON string syntax is a subset of JavaScript's).

    Raises ValueError for anything that is not a plain absolute http(s) URL or
    that carries characters able to break out of a string literal.
    """
    if not isinstance(url, str) or not url.strip():
        raise ValueError("URL must be a non-empty string")
    if '"' in url or '\\' in url:
        raise ValueError("URL contains a quote or backslash")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in url):
        raise ValueError("URL contains a control character")
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise ValueError("URL must be an absolute http(s) URL")
    return json.dumps(url, ensure_ascii=True)


def is_safe_crawl_url(url):
    """True when `url` can safely become a crawl target."""
    try:
        safe_js_url_literal(url)
        return True
    except ValueError:
        return False


def load_session():
    """Load previous session cookies, but only when persistence was opted in."""
    if not session_saving_enabled():
        return {}
    if os.path.exists(SESSION_FILE):
        try:
            with open(SESSION_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_session(cookies, local_storage=None):
    """Save the session for reuse in the user-private state directory.

    Writes atomically (temp file + os.replace) with 0600 permissions so a
    crashed run cannot leave a truncated cookie jar and no other local user can
    read the cookies. Returns True only when a file was actually written.
    """
    if not session_saving_enabled():
        return False

    session = {}
    if cookies:
        session['cookies'] = cookies
    if local_storage:
        session['localStorage'] = local_storage

    directory = os.path.dirname(os.path.abspath(SESSION_FILE)) or "."
    tmp_path = None
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".browserless-session-", dir=directory)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(session, f)
        # os.replace overwrites the destination name itself, so a pre-planted
        # symlink is replaced rather than followed.
        os.replace(tmp_path, SESSION_FILE)
        tmp_path = None
        return True
    except Exception as e:
        print(f"  Warning: Could not save session: {redact_secrets(e)}")
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return False


def crawl_page_browserql(url, session=None):
    """
    Crawl a single page using Browserless BrowserQL API.
    Uses stealth mode and human-like behavior for protected sites.
    """
    
    # GraphQL query with stealth and human-like options
    query = """
    query CrawlProtected($url: String!, $cookies: [CookieInput]) {
      goto(url: $url, options: { 
        stealth: true, 
        humanlike: true,
        timeout: 60000,
        cookies: $cookies
      }) {
        waitForTimeout(duration: 5000) {
          title
          text
          links
          url
          cookies {
            name
            value
            domain
            path
          }
        }
      }
    }
    """
    
    variables = {
        "url": url,
        "cookies": session.get('cookies', []) if session else []
    }
    
    try:
        response = requests.post(
            BROWSERLESS_URL,
            headers=browserless_headers(),
            json={"query": query, "variables": variables},
            timeout=70
        )
        response.raise_for_status()
        
        result = response.json()
        
        if result.get('errors'):
            error_msg = result['errors'][0].get('message', 'Unknown error')
            return {
                'url': url,
                'text': '',
                'error': redact_secrets(f"BrowserQL Error: {error_msg}"),
                'links': set(),
                'success': False,
                'title': '',
                'cookies': []
            }
        
        data = result.get('data', {}).get('goto', {}).get('waitForTimeout', {})
        
        if not data:
            return {
                'url': url,
                'text': '',
                'error': "No data returned from BrowserQL",
                'links': set(),
                'success': False,
                'title': '',
                'cookies': []
            }
        
        # Process links - convert to internal format
        raw_links = data.get('links', [])
        internal_links = set()
        for link in raw_links:
            if isinstance(link, str):
                full_url = normalize_url(link, url)
            elif isinstance(link, dict) and 'href' in link:
                full_url = normalize_url(link['href'], url)
            else:
                continue
                
            if is_internal(full_url) and is_valid_page(full_url):
                internal_links.add(full_url)
        
        return {
            'url': url,
            'text': data.get('text', ''),
            'links': internal_links,
            'success': True,
            'title': data.get('title', ''),
            'cookies': data.get('cookies', [])
        }
        
    except requests.exceptions.Timeout:
        return {
            'url': url,
            'text': '',
            'error': "Request timeout (70s)",
            'links': set(),
            'success': False,
            'title': '',
            'cookies': []
        }
    except Exception as e:
        # Operational exceptions are never page content and never carry the token.
        return {
            'url': url,
            'text': '',
            'error': redact_secrets(e),
            'links': set(),
            'success': False,
            'title': '',
            'cookies': []
        }


def crawl_page_function_api(url, session=None):
    """
    Fallback to Function API if BrowserQL fails.
    Includes advanced stealth configuration.
    """

    try:
        url_literal = safe_js_url_literal(url)
    except ValueError as e:
        return {
            'url': url,
            'text': '',
            'error': f"Invalid crawl URL: {e}",
            'links': set(),
            'success': False,
            'title': '',
            'cookies': []
        }

    cookies_json = json.dumps(session.get('cookies', [])) if session else '[]'
    
    puppeteer_code = f'''
export default async function ({{ page, context }}) {{
  try {{
    // Restore session cookies
    const cookies = {cookies_json};
    if (cookies && cookies.length > 0) {{
      await page.setCookie(...cookies);
    }}
    
    // Stealth configuration
    await page.setViewport({{ 
      width: 1920, 
      height: 1080,
      deviceScaleFactor: 1
    }});
    
    await page.setUserAgent(
      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
    );
    
    // Inject stealth scripts
    await page.evaluateOnNewDocument(() => {{
      Object.defineProperty(navigator, 'webdriver', {{ get: () => undefined }});
      Object.defineProperty(navigator, 'plugins', {{ get: () => [1, 2, 3, 4, 5] }});
      Object.defineProperty(navigator, 'languages', {{ get: () => ['en-US', 'en'] }});
    }});
    
    // Navigate (the URL is a validated JSON string literal, never raw source)
    const response = await page.goto({url_literal}, {{ 
      waitUntil: "networkidle2", 
      timeout: 60000 
    }});
    
    // Wait with random delay for human-like behavior
    await new Promise(r => setTimeout(r, 5000 + Math.floor(Math.random() * 3000)));
    
    // Check for CAPTCHA
    const isCaptcha = await page.$('iframe[src*="captcha"], iframe[src*="turnstile"], .cf-turnstile, #cf-turnstile');
    
    if (isCaptcha) {{
      // Wait longer for CAPTCHA to be solved or pass automatically
      await new Promise(r => setTimeout(r, 15000));
    }}
    
    // Extract data
    const data = await page.evaluate(() => {{
      document.querySelectorAll('script, style, nav, footer, iframe').forEach(el => el.remove());
      
      const links = Array.from(document.querySelectorAll('a[href]'))
        .map(a => a.getAttribute('href'))
        .filter(h => h && !h.startsWith('#') && !h.startsWith('javascript:'));
      
      const main = document.querySelector('main') || 
                   document.querySelector('article') || 
                   document.body;
      
      return {{
        title: document.title,
        text: main ? main.innerText : document.body.innerText,
        links: links,
        url: window.location.href
      }};
    }});
    
    // Save cookies
    const newCookies = await page.cookies();
    
    return {{
      data: {{
        ...data,
        cookies: newCookies,
        hasCaptcha: !!isCaptcha
      }},
      type: "application/json"
    }};
  }} catch (error) {{
    return {{
      data: {{
        title: "",
        text: "",
        error: error.message,
        links: [],
        cookies: [],
        hasCaptcha: false
      }},
      type: "application/json"
    }};
  }}
}}
'''
    
    try:
        response = requests.post(
            BROWSERLESS_FUNCTION_URL,
            headers=browserless_headers(content_type='application/javascript'),
            data=puppeteer_code,
            timeout=70
        )
        response.raise_for_status()
        
        result = response.json()
        data = result.get('data', {})

        if data.get('error'):
            return {
                'url': url,
                'text': '',
                'error': redact_secrets(data['error']),
                'links': set(),
                'success': False,
                'title': '',
                'cookies': []
            }
        
        # Process links
        internal_links = set()
        for link in data.get('links', []):
            full_url = normalize_url(link, url)
            if is_internal(full_url) and is_valid_page(full_url):
                internal_links.add(full_url)
        
        return {
            'url': url,
            'text': data.get('text', ''),
            'links': internal_links,
            'success': True,
            'title': data.get('title', ''),
            'cookies': data.get('cookies', [])
        }
        
    except Exception as e:
        # Operational exceptions are never page content and never carry the token.
        return {
            'url': url,
            'text': '',
            'error': redact_secrets(e),
            'links': set(),
            'success': False,
            'title': '',
            'cookies': []
        }


def crawl_page(url, session=None, use_browserql=True):
    """Crawl a page using the best available method."""

    if not is_safe_crawl_url(url):
        return {
            'url': url,
            'text': '',
            'error': "Invalid crawl URL: URL must be an absolute http(s) URL without quotes, backslashes or control characters",
            'links': set(),
            'success': False,
            'title': '',
            'cookies': []
        }

    if use_browserql:
        result = crawl_page_browserql(url, session)
        if result['success']:
            return result
        print(f"  BrowserQL failed, trying Function API...")
    
    return crawl_page_function_api(url, session)


def write_markdown(crawled, depth_map, output_file, pages_with_captcha=0, session_file=None):
    """Write the crawl report, redacting credentials and separating operational errors."""
    session_file = SESSION_FILE if session_file is None else session_file
    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(f"# Crawled Content - {redact_secrets(BASE_URL)}\n\n")
        f.write(f"**Max Depth:** {MAX_DEPTH}\n")
        f.write(f"**Pages Crawled:** {len(crawled)}\n")
        f.write(f"**Method:** Browserless.io (Protected Mode)\n")
        f.write(f"**CAPTCHA Encounters:** {pages_with_captcha}\n")
        f.write(f"**Session File:** {redact_secrets(session_file)}\n\n")
        f.write("---\n\n")
        
        for url in sorted(crawled.keys()):
            page = crawled[url]
            f.write(f"## {url}\n\n")
            f.write(f"**Depth:** {depth_map[url]}\n")
            f.write(f"**Status:** {'Success' if page['success'] else 'Failed'}\n")
            if page['title']:
                f.write(f"**Title:** {page['title']}\n")
            f.write("\n")
            
            if page['links']:
                f.write(f"**Links ({len(page['links'])}):**\n")
                for link in sorted(page['links'])[:20]:
                    f.write(f"- {link}\n")
                f.write("\n")

            error = page.get('error')
            if error:
                f.write(f"**Error:** {redact_secrets(error)}\n\n")

            text = redact_secrets(page.get('text') or '')
            if text:
                f.write("**Content:**\n\n```\n")
                f.write(text)
                f.write("\n```\n\n")

            f.write("---\n\n")


def main():
    global BASE_URL, MAX_DEPTH, OUTPUT_FILE
    BASE_URL = sys.argv[1] if len(sys.argv) > 1 else "https://example.com"
    MAX_DEPTH = int(sys.argv[2]) if len(sys.argv) > 2 else 1
    OUTPUT_FILE = sys.argv[3] if len(sys.argv) > 3 else "crawled-content.md"

    if not API_KEY:
        print("Error: BROWSERLESSIO_API_KEY environment variable not set")
        sys.exit(1)

    print(f"Crawling with Browserless.io (Protected Mode): {BASE_URL}")
    print(f"Max depth: {MAX_DEPTH}")
    print(f"Output: {OUTPUT_FILE}")
    if session_saving_enabled():
        print(f"Session file: {SESSION_FILE} (cookies are sensitive; keep this file private)")
    else:
        print("Session persistence: disabled (set BROWSERLESS_SESSION_SAVE=1 or pass a session path to enable)")
    print()
    
    # Load previous session
    session = load_session()
    if session:
        print(f"Loaded session with {len(session.get('cookies', []))} cookies")
    
    crawled = {}
    to_crawl = {normalize_url(BASE_URL)}
    depth_map = {normalize_url(BASE_URL): 0}
    
    pages_with_captcha = 0
    
    while to_crawl:
        url = to_crawl.pop()
        current_depth = depth_map[url]
        
        if url in crawled:
            continue
        
        print(f"[Depth {current_depth}] Crawling: {url}")
        
        # Try BrowserQL first, fall back to Function API
        page_data = crawl_page(url, session, use_browserql=True)
        crawled[url] = page_data
        
        # Keep cookies for the next request in this run, and persist only if opted in
        if page_data.get('cookies'):
            save_session(page_data['cookies'])
            session = {'cookies': page_data['cookies']}
        
        if page_data['success']:
            print(f"  ✓ Success: {page_data['title'][:60]}... ({len(page_data['links'])} links)")
            
            # Track CAPTCHA encounters
            if 'captcha' in page_data.get('text', '').lower() or page_data.get('hasCaptcha'):
                pages_with_captcha += 1
            
            # Add new links if we haven't reached max depth
            if current_depth < MAX_DEPTH:
                for link in page_data['links']:
                    if not is_safe_crawl_url(link):
                        print(f"  ! Skipping unsafe URL: {link[:80]!r}")
                        continue
                    if link not in crawled and link not in to_crawl:
                        to_crawl.add(link)
                        depth_map[link] = current_depth + 1
        else:
            print(f"  ✗ Failed: {redact_secrets(page_data.get('error', ''))[:100]}")
        
        # Random delay between requests to avoid rate limiting
        if to_crawl:
            delay = 2 + random.random() * 3  # 2-5 seconds
            time.sleep(delay)
    
    print(f"\n{'='*50}")
    print(f"Crawled {len(crawled)} pages")
    print(f"Pages with CAPTCHA: {pages_with_captcha}")
    if session_saving_enabled():
        print(f"Session saved to: {SESSION_FILE}")
    else:
        print("Session persistence disabled; no cookies were written to disk")
    
    # Write to file
    session_note = SESSION_FILE if session_saving_enabled() else "not saved (persistence disabled)"
    write_markdown(
        crawled,
        depth_map,
        OUTPUT_FILE,
        pages_with_captcha=pages_with_captcha,
        session_file=session_note,
    )
    
    print(f"Saved to: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
