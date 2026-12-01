"""Optional HTML/JavaScript smoke test. Requires Playwright and a Chromium build."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import urlopen

from playwright.sync_api import sync_playwright


def main():
    root = Path(__file__).resolve().parents[1]
    with socket.socket() as lease:
        lease.bind(('127.0.0.1', 0))
        port = lease.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    with tempfile.TemporaryDirectory() as temp:
        cmd = ('from pathlib import Path; import sys; import uvicorn; '
               'from smart_intersection.app import create_app; '
               'uvicorn.run(create_app(runtime=Path(sys.argv[1])), host="127.0.0.1", port=int(sys.argv[2]))')
        env = dict(os.environ, PYTHONPATH=os.pathsep.join((str(root / 'src'), str(root))))
        server = subprocess.Popen([sys.executable, '-c', cmd, temp, str(port)], cwd=root, env=env)
        try:
            for _ in range(80):
                try:
                    with urlopen(url + '/api/health', timeout=.25):
                        break
                except URLError:
                    if server.poll() is not None:
                        raise RuntimeError('Dashboard server exited')
                    time.sleep(.1)
            else:
                raise RuntimeError('Dashboard server did not start')
            exercise_browser(url)
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def exercise_browser(url):
    with sync_playwright() as p:
        executable = os.environ.get('SI_CHROMIUM')
        browser = p.chromium.launch(executable_path=executable,
                                    args=['--no-sandbox', '--no-zygote', '--single-process'])
        page = browser.new_page(viewport={'width': 1280, 'height': 800})
        page.set_default_timeout(8000)
        errors = []
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.goto(url)
        page.get_by_text('Control Center online').wait_for()
        for image in page.locator('#overview img').all():
            assert image.evaluate('image => image.complete && image.naturalWidth > 0')
        if os.environ.get('SI_SMOKE_SCREENSHOT'):
            page.screenshot(path=os.environ['SI_SMOKE_SCREENSHOT'])
        page.get_by_role('button', name='Open scenario').click()
        page.get_by_role('heading', name='Stage plan').wait_for()
        assert page.get_by_role('button', name='Run', exact=True).is_disabled()
        page.locator('input[name="linear_speed_mps"]').fill('0.10')
        page.locator('input[name="turn_rate_radps"]').fill('0.30')
        page.get_by_role('button', name='Save', exact=True).click()
        page.get_by_text('Scenario saved', exact=True).wait_for()
        page.get_by_role('button', name='Deploy', exact=True).click()
        page.get_by_text('Connect every required robot before deployment or verification', exact=True).wait_for()
        for name in ('Robots', 'Infrastructure', 'CARLA', 'AI Safety', 'Settings'):
            page.get_by_role('button', name=name, exact=True).click()
            page.get_by_role('heading', name=name, exact=True).wait_for()
        page.set_viewport_size({'width': 390, 'height': 844})
        page.get_by_role('button', name='Control Center', exact=True).click()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert not errors, errors
        print('Chromium passed: routes, asset loading, edit/save, execution lock, and narrow layout.')
        browser.close()


if __name__ == '__main__':
    main()
