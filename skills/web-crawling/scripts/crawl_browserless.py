#!/usr/bin/env python3
"""
Web crawler using Browserless.io cloud browser service.
For sites with JavaScript rendering or bot protection.

Requires BROWSERLESSIO_API_KEY environment variable.
"""

import requests
import json
import os
import re
import sys
from urllib.parse import urljoin, urlparse

# Configuration (argv is read in main() so importing the module has no side effects)
BASE_URL = "https://example.com"
MAX_DEPTH = 1
OUTPUT_FILE = "crawled-content.md"

API_KEY = os.environ.get('BROWSERLESSIO_API_KEY')

# The token travels in the Authorization header, never in the URL query string,
# so it cannot be captured by proxy logs, HTTP error text or request traces.
BROWSERLESS_URL = "https://production-sfo.browserless.io/function"
REDACTED = "<redacted>"


def redact_secrets(text):
    """Strip the Browserless token (and any token= query value) from text."""
    if text is None:
        return None
    redacted = str(text)
    if API_KEY:
        redacted = redacted.replace(API_KEY, REDACTED)
    # Defence in depth: also catch a rotated or unrelated token echoed in an error.
    return re.sub(r'(?i)(token=)[^\s&\'\"]+', r'\1' + REDACTED, redacted)


def browserless_headers(content_type="application/javascript"):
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


def crawl_page(url):
    """Crawl a single page using Browserless.io"""

    try:
        url_literal = safe_js_url_literal(url)
    except ValueError as e:
        return {
            'url': url,
            'text': '',
            'error': f"Invalid crawl URL: {e}",
            'links': set(),
            'success': False,
            'title': ''
        }

    puppeteer_code = f'''
export default async function ({{ page }}) {{
  try {{
    // Navigate to page (the URL is a validated JSON string literal, never raw source)
    const response = await page.goto({url_literal}, {{ 
      waitUntil: "networkidle2", 
      timeout: 30000 
    }});
    
    // Wait for content to settle
    await new Promise(r => setTimeout(r, 3000));
    
    // Extract data
    const data = await page.evaluate(() => {{
      // Remove script/style elements
      document.querySelectorAll('script, style, nav, footer, iframe').forEach(el => el.remove());
      
      // Get links
      const links = Array.from(document.querySelectorAll('a[href]'))
        .map(a => a.getAttribute('href'))
        .filter(h => h && !h.startsWith('#') && !h.startsWith('javascript:'));
      
      // Get text
      const main = document.querySelector('main') || 
                   document.querySelector('article') || 
                   document.body;
      
      return {{
        title: document.title,
        text: main ? main.innerText : document.body.innerText,
        links: links,
        status: 'success'
      }};
    }});
    
    return {{
      data: data,
      type: "application/json"
    }};
  }} catch (error) {{
    return {{
      data: {{
        title: "",
        text: "",
        error: error.message,
        links: [],
        status: "error"
      }},
      type: "application/json"
    }};
  }}
}}
'''
    
    try:
        response = requests.post(
            BROWSERLESS_URL,
            headers=browserless_headers(),
            data=puppeteer_code,
            timeout=55  # 60 second limit on free tier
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
                'title': ''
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
            'success': 'error' not in data.get('status', ''),
            'title': data.get('title', '')
        }
    except Exception as e:
        # Operational exceptions are never page content and never carry the token.
        return {
            'url': url,
            'text': '',
            'error': redact_secrets(e),
            'links': set(),
            'success': False,
            'title': ''
        }


def write_markdown(crawled, depth_map, output_file, base_url=None):
    """Write the crawl report, redacting credentials and separating operational errors."""
    base_url = base_url or BASE_URL
    with open(output_file, 'w', encoding='utf-8') as f:
        f.write(f"# Crawled Content - {redact_secrets(base_url)}\n\n")
        f.write(f"**Max Depth:** {MAX_DEPTH}\n")
        f.write(f"**Pages Crawled:** {len(crawled)}\n")
        f.write(f"**Method:** Browserless.io\n\n")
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

    print(f"Crawling with Browserless.io: {BASE_URL}")
    print(f"Max depth: {MAX_DEPTH}")
    print(f"Output: {OUTPUT_FILE}")
    print()
    
    crawled = {}
    to_crawl = {normalize_url(BASE_URL)}
    depth_map = {normalize_url(BASE_URL): 0}
    
    while to_crawl:
        url = to_crawl.pop()
        current_depth = depth_map[url]
        
        if url in crawled:
            continue
        
        print(f"[Depth {current_depth}] Crawling: {url}")
        
        page_data = crawl_page(url)
        crawled[url] = page_data
        
        if page_data['success']:
            print(f"  ✓ Success: {page_data['title'][:50]}... ({len(page_data['links'])} links)")
            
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
    
    print(f"\nCrawled {len(crawled)} pages")
    
    # Write to file
    write_markdown(crawled, depth_map, OUTPUT_FILE)
    
    print(f"Saved to: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
