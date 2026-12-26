"""Run the small Windows suite. No model, user profile or API key required."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CASES = [
    ['tests/test_worker_options.py'],
    ['tests/test_task_contract.py'],
    ['tests/test_audio_start.py'],
    ['tests/test_player_resilience.py'],
    ['tests/test_bilibili_import.py'],
    ['tests/test_zip_install.py'],
    ['tests/test_editor_location.py'],
    ['tests/vision/test_completion.py'],
    ['tests/vision/test_responses.py'],
    ['tests/test_release_privacy.py'],
    ['tests/vision/test_components.py', 'Links.test_platform_boundary', 'Links.test_bili',
     'Links.test_reject', 'Links.test_partial_and_interrupted_download'],
]


def main():
    (ROOT / '.build').mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / '.build') as scratch:
        env = dict(os.environ, PIANOSCORE_DATA=scratch, QT_QPA_PLATFORM='offscreen')
        for args in CASES:
            print('Running', args[0], flush=True)
            subprocess.run([sys.executable, '-E', '-s', '-B', '-X', 'utf8', *args],
                           check=True, cwd=ROOT, env=env)


if __name__ == '__main__':
    main()
