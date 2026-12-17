import json
import os
import platform
import re
import shutil
import subprocess
import sys
from platform import node

import feedparser
from natsort import natsorted

import folders

from pushbullet import Pushbullet  # to show notifications
from pushbullet_api_key import api_key  # local file, keep secret!
from folders import misc_folder, docs_folder


def conda_packages() -> dict[str, tuple[str, str]]:
    """Return a list of packages installed in Conda environment."""
    print('Listing Conda packages')
    version = sys.version_info
    # guess name if env not defined: convention is e.g. py313
    env_name = os.environ.get('CONDA_DEFAULT_ENV', f'py{version.major}{version.minor}')
    # list command will fail and raise an exception here if env_name is invalid
    conda_path = os.path.join(folders.user_profile, "Miniconda3", "Scripts", "conda.exe")
    output = run_command([conda_path, 'list', '-n', env_name])
    conda_packages = {}
    for line in output:
        if line.startswith('#'):
            continue
        try:
            name, version, build_channel = re.split(r'\s+', line, maxsplit=2)
        except ValueError:
            continue
        conda_packages[name] = (version, build_channel)
    print(len(conda_packages), 'packages installed')
    return conda_packages


def get_rss() -> dict[str, str]:
    """Return a list of packages from the Anaconda RSS feed."""
    print('Getting Anaconda RSS feed')
    is_64bits = sys.maxsize > 2 ** 32
    computer = platform.uname()
    if computer.processor == 'aarch64':
        my_arch = 'linux-aarch64'
    else:
        my_arch = {'Linux': 'linux', 'Windows': 'win'}[computer.system] + ('-64' if is_64bits else '-32')

    url = 'https://repo.anaconda.com/pkgs/rss.xml'
    feed = feedparser.parse(url)
    if feed.status != 200:
        return {}
    packages = {}
    for entry in feed.entries:
        # e.g. uuid-utils 0.12.0 [linux-64, linux-aarch64, osx-arm64, win-64]
        name, version, architectures = entry.title.split(' ', maxsplit=2)
        if my_arch in architectures or 'noarch' in architectures:
            packages[name] = version
    print(len(packages), 'packages available')
    return packages


def check_chocolatey_packages() -> str:
    """Use Chocolatey to check if any of its packages need updating."""
    print('Listing outdated Chocolatey packages')
    if sys.platform != 'win32':  # choco is a Windows thing
        return ''
    outdated = run_command(['choco', 'outdated', '-r'])
    to_upgrade = ''
    for line in outdated:  # e.g. autohotkey|1.1.37.1|2.0.19|true
        if line.count('|') < 3:
            continue
        package, old, new, pinned = line.split('|')
        if pinned == 'true':
            continue
        to_upgrade += f'{package}: {old} ➡  {new}\n'
        # display release notes if available
        info = run_command(['choco', 'info', package])
        for info_line in info:
            notes_header = ' Release Notes:'
            if info_line.startswith(notes_header):
                print(package)
                print(info_line[len(notes_header):])
    if to_upgrade:
        print('Running Chocolatey upgrade process')
        # generate the custom event that runs Chocolatey update
        # see https://qtechbabble.wordpress.com/2021/09/09/use-system-events-to-trigger-administrator-scheduled-tasks-from-a-standard-user-account/
        # source: BenShepherdCustomEvent
        # id: 8072
        trigger_update()
    return to_upgrade


def trigger_update() -> None:
    """Trigger the Task Scheduler custom event that runs the Chocolatey upgrade process."""
    powershell_command = 'powershell -command "Write-EventLog -LogName Application -Source ' + \
                         "'BenShepherdCustomEvent' -EntryType Information -EventId 8072 " + \
                         "-Message 'Admin client_session started.'\""
    run_command(powershell_command)


def run_command(command: str | list[str]) -> list[str]:
    """Runs a command and returns the output split into lines."""
    try:
        output = subprocess.check_output(command, timeout=60)
    except subprocess.TimeoutExpired as timed_out:
        output = timed_out.output or b''
    if sys.platform == 'win32':
        return output.decode('cp1252', 'ignore').split('\r\n')
    else:
        return output.decode('utf-8', 'ignore').split('\n')


def pip_outdated() -> set[str]:
    """Return a set of pip outdated packages (i.e. installed version < available version)."""
    outdated = run_command(['pip', 'list', '--outdated'])
    return {line.split()[0] for line in outdated[2:-1]}  # skip header and last blank line


def do_pip_updates() -> str:
    """Install upgrades to pip packages from requirements.txt."""
    update_list = ''
    for folder in (misc_folder, docs_folder):
        packages = folder / 'Scripts' / 'requirements.txt'
        pip_output = run_command([sys.executable, '-m', 'pip', 'install', '-q', '-r', packages, '-U', '--report', '-'])
        update_report = json.loads(''.join(pip_output))
        for package in update_report['install']:
            update_list += f'⬆️ {package["metadata"]["name"]} {package["metadata"]["version"]}\n'
    return update_list


def do_conda_updates() -> str:
    """Install upgrades to conda packages."""
    update_list = ''
    conda_output = run_command([(shutil.which('conda')), 'update', '--all', '--yes', '--json', '-p', sys.prefix])
    data = json.loads(''.join(conda_output))
    actions = data.get("actions", {})
    if isinstance(actions, list):
        actions = actions[0] if actions else {}
    old_pkgs = {pkg["name"]: pkg["version"] for pkg in actions.get("UNLINK", [])}
    new_pkgs = {pkg["name"]: pkg["version"] for pkg in actions.get("LINK", [])}
    return '\n'.join([
        f'⬆️ {name} {old_pkgs[name]} ➡  {new_pkgs[name]}'
        for name in old_pkgs.keys() & new_pkgs.keys()
        if old_pkgs[name] != new_pkgs[name]
    ])

def find_new_python_packages(**kwargs) -> str:
    """Return a list of new available packages, from conda, pip and chocolatey."""
    return ''.join([
        do_conda_updates(),
        do_pip_updates(),
        check_chocolatey_packages()
    ]) if sys.platform == 'win32' else do_pip_updates()


def check_updated() -> None:
    """Runs after upgrade. Read the list of updated packages and notify."""
    toast = ''
    upgrade_output_file = f'choco-upgrade-{node()}.txt'
    upgrade_output = open(upgrade_output_file).read().splitlines()
    icon = ''
    for line in upgrade_output:
        match line:
            case 'Upgraded:':
                icon = '⬆️'
            case 'Failures':
                icon = '❌'
            case 'Warnings':
                icon = '⚠️'
            case s if s.startswith(' - '):
                if icon and not any(('.install' in line, 'pinned' in line)):
                    toast += f'{icon} {line[3:]}\n'

    if not toast:
        toast = f'No upgrades, no failures\nCheck {upgrade_output_file}'
    Pushbullet(api_key).push_note('🍫 Chocolatey updates', toast)


if __name__ == '__main__':
    # this runs from choco-update.bat - DON'T CHANGE
    if len(sys.argv) > 1 and sys.argv[1] == 'check_updated':
        check_updated()
    else:
        # change THIS BIT for testing!
        print(find_new_python_packages())
