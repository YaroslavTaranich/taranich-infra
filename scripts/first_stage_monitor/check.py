"""Read-only 4stage HTTPS checks. No cookies, credentials or form requests."""
import concurrent.futures
import sys
import time
import urllib.request
import xml.etree.ElementTree as xml

BASE = "https://4stage.ru"
PAGES = ("/", "/zvuk", "/svet", "/scena")
PATHS = (*PAGES, "/robots.txt", "/sitemap.xml")


def check(path):
    url = BASE + path
    request = urllib.request.Request(url, headers={"User-Agent": "4stage-availability/1.0"})
    with urllib.request.urlopen(request, timeout=12) as response:
        if response.geturl() != url or response.status != 200:
            raise ValueError("unexpected redirect or status")
        body = response.read(2_000_000).decode("utf-8")
    if path == "/robots.txt":
        valid = "Sitemap: " + BASE + "/sitemap.xml" in body.splitlines()
    elif path == "/sitemap.xml":
        urls = {loc.text for loc in xml.fromstring(body).iterfind(".//{*}loc")}
        valid = all(BASE + page in urls for page in PAGES)
    else:
        valid = "<h1" in body and f'rel="canonical" href="{url}"' in body
    if not valid:
        raise ValueError("unexpected response")


def probe(path):
    for attempt in range(2):
        try:
            check(path)
            return True
        except (OSError, ValueError, xml.ParseError) as error:
            if attempt:
                print(path, type(error).__name__, getattr(error, "code", ""), flush=True)
                return False
            time.sleep(3)


if __name__ == "__main__":
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as workers:
        results = list(workers.map(probe, PATHS))
    print(f"4stage HTTPS {sum(results)}/{len(results)}")
    sys.exit(0 if all(results) else 1)
