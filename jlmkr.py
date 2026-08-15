#!/usr/bin/env python3

"""
Create persistent Linux 'Jails' on TrueNAS CE, with full access to all \
files via bind mounts, thanks to systemd-nspawn!
"""

__version__ = '3.1.1'
__author__ = 'Jip-Hop'
__credits__ = 'kuya1284'
__copyright__ = 'Copyright (C) 2023, Jip-Hop'
__license__ = 'LGPL-3.0-only'
__disclaimer__ = 'USE THIS SCRIPT AT YOUR OWN RISK! IT COMES WITHOUT WARRANTY AND IS NOT SUPPORTED BY IXSYSTEMS.'

import argparse
import configparser
import csv
import hashlib
import io
import json
import os
import platform
import re
import readline
import requests
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

from collections import defaultdict
from inspect import cleandoc
from packaging.version import parse as parse_version
from pathlib import Path
from textwrap import dedent
from threading import Thread, Event

# Use mostly default settings for systemd-nspawn but with systemd-run
# instead of a service file:
# <https://github.com/systemd/systemd/blob/main/units/systemd-nspawn%40.service.in>
#
# Use TasksMax=infinity since this is what Docker does:
# <https://github.com/docker/engine/blob/master/contrib/init/systemd/docker.service>
#
# Use SYSTEMD_NSPAWN_LOCK=0; otherwise Jail won't start after a shutdown
#
# Would give "directory tree currently busy" error and I'd have to run
# `rm /run/systemd/nspawn/locks/*` and remove the .lck file from
# jail_path
#
# Disabling locking isn't a big deal as systemd-nspawn will prevent
# starting a container with the same name anyway: as long as Jails are
# being started using this script, it won't be possible to start the
# same Jail twice
#
# Always add --bind-ro=/sys/module to make lsmod happy
# <https://manpages.debian.org/bookworm/manpages/sysfs.5.en.html>

class KeyValueParser(configparser.ConfigParser):
    # Used in parser getters to indicate the default behavior when a
    # specific option is not found, which is needed to ensure `None` as a
    # valid fallback value.
    _UNSET = object()

    DEFAULT_CONFIG = """
# Toggle the startup flag to control the Jails that should be started 
# when the host OS boots up 
startup=0

# Toggle cloud-init; this setting will be used to determine the Linux 
# variant to download when creating a new Jail, as well as to determine
# how the hostname should be initialized/updated whenever the setting is 
# changed
cloud=0

# Timeout in seconds for the initial setup; this should be increased to 
# a higher value if you plan your setup defined in cloud_init or 
# initial_setup may take a while (i.e. if it exceeds 90 seconds). For 
# example, if you plan to install or upgrade several OS packages during 
# your initial setup, then it would be a good idea to increase the  
# timeout to 300 seconds or higher. Your Internet bandwidth could also  
# be a factor that will help determine an appropriate value.
initial_setup_timeout=90

# Set a custom internal hostname inside the Jail or leave empty to 
# automatically use the Jail's name for the hostname
hostname=

# Toggle Secure Computing Mode (seccomp); disabling seccomp 
# filtering improves performance but at the expense of security
seccomp=1

# Linux Distro and release to use when creating a new Jail
distro=debian
release=bookworm

# Intel and NVIDIA GPU passthrough settings
gpu_passthrough_intel=0
gpu_passthrough_nvidia=0

# Below you may add additional systemd-nspawn flags behind
# systemd_nspawn_user_args=
# To mount host storage in the Jail, you may add: --bind='/mnt/pool/dataset:/home'
# To readonly mount host storage, you may add: --bind-ro=/etc/certificates
# To use Macvlan networking add: --network-macvlan=eno1 --resolv-conf=bind-host
# To use Bridge networking add: --network-bridge=br1 --resolv-conf=bind-host
# Ensure to change eno1/br1 to the interface name you want to use
# To allow syscalls required by Docker add: --system-call-filter='add_key keyctl bpf'
systemd_nspawn_user_args=

# Specify command/script to run on the HOST before starting the Jail. 
# For example, load kernel modules and config kernel settings. Some of
# the commands here could also be handled by cloud_init option as well.
pre_start_hook=
# pre_start_hook=
#   #!/usr/bin/bash
#   set -euo pipefail
#   echo 'PRE_START_HOOK_EXAMPLE'
#   echo 1 > /proc/sys/net/ipv4/ip_forward
#   modprobe br_netfilter
#   echo 1 > /proc/sys/net/bridge/bridge-nf-call-iptables
#   echo 1 > /proc/sys/net/bridge/bridge-nf-call-ip6tables

# Specify command/script to run on the HOST after starting the Jail
# For example to attach to multiple bridge interfaces
# when using --network-veth-extra=ve-myjail-1:veth1
post_start_hook=
# post_start_hook=
#   #!/usr/bin/bash
#   set -euo pipefail
#   echo 'POST_START_HOOK_EXAMPLE'
#   ip link set dev ve-myjail-1 master br2
#   ip link set dev ve-myjail-1 up

# Specify a command/script to run on the HOST after stopping the Jail
post_stop_hook=
# post_stop_hook=echo 'POST_STOP_HOOK_EXAMPLE'

# Specify command/script to run IN THE JAIL on the first start (once
# networking is ready in the Jail). Useful to install packages on top of
# the base rootfs. The cloud_init option may be used instead of Linux 
# distros that support cloud-init.
initial_setup=
# initial_setup=bash -c 'apt-get update && apt-get -y upgrade'

# Specify command/script to run IN THE JAIL on the first start using 
# cloud-init for Linux distros that support it. Useful to install  
# packages on top of the base rootfs. This can be used in lieu of  
# initial_setup and some commands in pre_start_hook. Requires cloud=1.
# See https://cloudinit.readthedocs.io/en/latest/reference/examples.html
cloud_init=
# cloud_init=
#   #cloud-config
#   
#   # Set timezone
#   timezone: America/Los_Angeles
# 
#   # Enable Docker sysctl values
#   write_files:
#     - path: /etc/sysctl.d/20-docker.conf
#       content: |
#         net.ipv4.conf.all.forwarding=1
#         net.bridge.bridge-nf-call-iptables=1
#         net.bridge.bridge-nf-call-ip6tables=1
#   
#   # Upgrade existing packages
#   package_update: true
#   package_upgrade: true

# Usually no need to change systemd_run_default_args
systemd_run_default_args=
  --collect
  --property=Delegate=yes
  --property=RestartForceExitStatus=133
  --property=SuccessExitStatus=133
  --property=TasksMax=infinity
  --property=Type=notify
  --setenv=SYSTEMD_NSPAWN_LOCK=0
  --property=KillMode=mixed

# Usually no need to change systemd_nspawn_default_args
systemd_nspawn_default_args=
  --bind-ro=/sys/module
  --boot
  --inaccessible=/sys/module/apparmor
  --quiet
  --keep-unit
"""

    """
    Simple comment preserving parser based on ConfigParser. Reads a file
    containing key/value pairs and/or comments. Values can span multiple
    lines, as long as they are indented deeper than the first line of
    the value. Comments or keys must NOT be indented.
    """
    def __init__(self, *args, **kwargs):
        # Set defaults if not specified by user
        if 'interpolation' not in kwargs:
            kwargs['interpolation'] = None
        if 'allow_no_value' not in kwargs:
            kwargs['allow_no_value'] = True
        if 'comment_prefixes' not in kwargs:
            kwargs['comment_prefixes'] = '#'

        super().__init__(*args, **kwargs)

        # Backup _comment_prefixes
        self._comment_prefixes_backup = self._comment_prefixes

        # Unset _comment_prefixes so comments won't be skipped
        self._comment_prefixes = ()

        # Starting point for the comment IDs
        self._comment_id = 0

        # Default delimiter to use
        delimiter = self._delimiters[0] or ''
        escaped_delim = re.escape(delimiter)

        # Template to store comments as key value pair
        self._comment_template = '#{0} ' + delimiter + ' {1}'

        # Regex to match the comment prefix
        self._comment_regex = re.compile(r'^#\d+\s*' + escaped_delim + r'[^\S\n]*')

        # Regex to match a line containing an option/key
        self._key_regex = re.compile(r'^\S+[^' + escaped_delim + '\n]+' + escaped_delim)

        # Regex to match cosmetic newlines (skips newlines in multiline
        # values);  consecutive whitespace from start of line followed
        # by a line not starting with whitespace
        self._cosmetic_newlines_regex = re.compile(r'^(\s+)(?=^\S)', re.MULTILINE)

        # Dummy section name
        self._section_name = 'a'

        # Prefix to help with preserving indentations, which is
        # primarily needed for cloud-init but could be useful for other
        # things like scripts
        self._indentation_saver = '||'


    def _find_cosmetic_newlines(self, text):
        # Indices of the lines containing cosmetic newlines
        cosmetic_newline_indices = set()

        for match in re.finditer(self._cosmetic_newlines_regex, text):
            start_index = text.count('\n', 0, match.start())
            end_index = start_index + text.count('\n', match.start(), match.end())
            cosmetic_newline_indices.update(range(start_index, end_index))

        return cosmetic_newline_indices


    def my_read_file(self, fp, source=None):
        """
        Customized version of configparser.ConfigParser.read_file() to
        preserve comments and places the config lines in a dummy section
        instead of in [DEFAULT].
        """
        lines = fp.readlines()
        cosmetic_newline_indices = self._find_cosmetic_newlines(''.join(lines))

        # Preprocess config file to preserve comments
        for i, line in enumerate(lines):
            if line.startswith(('[DEFAULT]', f'[{self._section_name}]')):
                continue

            if i in cosmetic_newline_indices or line.startswith(self._comment_prefixes_backup):
                # Store cosmetic newline or comment with unique key
                lines[i] = self._comment_template.format(self._comment_id, line)

                self._comment_id += 1
                continue

            # Do not modify lines containing the option/key
            if re.search(self._key_regex, line):
                continue


            # Prefix with spaces and a double pipe to preserve
            # indentations, which will be especially useful for
            # initial_setup and cloud_init
            lines[i] = f'  {self._indentation_saver}{line}'

        # Convert to in-memory file and prepend the dummy section header
        lines = io.StringIO(f'[{self._section_name}]\n' + ''.join(lines))

        if source is None:
            try:
                source = fp.name
            except AttributeError:
                source = '<???>'

        super().read_file(lines, source)


    def my_read(self, file_path):
        """
        Customized version of configparser.ConfigParser.read() to
        preserve comments and places the config lines in a dummy section
        instead of in [DEFAULT].
        """
        try:
            with open(file_path, encoding=io.text_encoding(None)) as fp:
                self.my_read_file(fp)
        except OSError:
            return False

        return True


    def my_read_string(self, string):
        """
        Customized version of configparser.ConfigParser.read_string() to
        preserve comments and places the config lines in a dummy section
        instead of in [DEFAULT].
        """

        # Convert config to in-memory file
        self.my_read_file(io.StringIO(string), '<string>')


    def read_default_string(self, string):
        # Ignore all comments when parsing default key/values
        string = [l for l in string.splitlines() if not l.startswith(self._comment_prefixes_backup)]
        string = '\n'.join(string)

        self.my_read_string(f'[DEFAULT]\n{string}')


    def _my_write_section(self, fp, section_name, section_items, delimiter, indent='\t'):
        """
        Customized version of configparser.ConfigParser._write_section()
        to indent multi-line values with a custom indentation.
        """
        fp.write('[{}]\n'.format(section_name))

        for key, value in section_items:
            value = self._interpolation.before_write(self, section_name, key, value)

            if value is not None or not self._allow_no_value:
                value = delimiter + str(value).replace('\n', f'\n{indent}')
            else:
                value = ''

            fp.write('{}{}\n'.format(key, value))

        fp.write('\n')


    def my_write(self, fp, indent='\t'):
        """
        Customized version of configparser.ConfigParser.write() to
        prevent delimiters around keys and values from being surrounded
        by spaces and to leverage `_my_write_section()` in order to
        indent multi-line values with a custom indentation.
        """
        # Write the config to an in-memory file
        with io.StringIO() as in_mem_file:
            delimiter = self._delimiters[0]
            default_section = self.default_section
            defaults = self._defaults
            sections = self._sections

            if defaults:
                items = defaults.items()
                self._my_write_section(in_mem_file, default_section, items, delimiter, indent)

            for section in sections:
                items = sections[section].items()
                self._my_write_section(in_mem_file, section, items, delimiter, indent)

            # Start from the beginning before parsing each line
            in_mem_file.seek(0)
            line = in_mem_file.readline()

            # Remove all lines until the dummy section header is reached
            while line.strip() != f'[{self._section_name}]':
                line = in_mem_file.readline()

            lines = in_mem_file.readlines()

        for i, line in enumerate(lines):
            # Remove the comment ID prefix, as well as the indentation
            # prefix
            line = self._comment_regex.sub('', line, 1)
            lines[i] = line.removeprefix(f'{indent}{self._indentation_saver}')

        fp.write(''.join(lines).rstrip())


    def init_defaults(self):
        # Read default config to fall back to default values for keys
        # not found in the jail_config_path file
        self.read_default_string(self.DEFAULT_CONFIG)


    def parse_config_file(self, jail_config_path):
        try:
            with jail_config_path.open('r') as fp:
                self.my_read_file(fp)
        except FileNotFoundError:
            Message.eprint(f'Unable to find config file: {jail_config_path}')
            return False

        return True


    def my_set(self, option, value):
        """
        Sets value for specified option key.
        """
        if isinstance(value, bool):
            value = str(int(value))
        elif isinstance(value, list):
            value = str('\n    '.join(value))
        elif not isinstance(value, str):
            value = str(value)

        super().set(self._section_name, option, value)


    def my_get(self, option, fallback=_UNSET):
        """
        Returns the value for specified option key.
        """
        value = super().get(self._section_name, option, fallback=fallback)

        if isinstance(value, str) and self._indentation_saver in value:
            value = value.replace(self._indentation_saver, '').strip('\r\n')

            # Custom dedent; dedent() can't be used because there may be
            # new lines that are empty and without the indentation
            lines = value.splitlines()
            line = lines[0]
            indent = line[:len(line) - len(line.lstrip())]

            value = [line.removeprefix(indent) for line in lines]
            value = '\n'.join(value)

        return value


    def my_getboolean(self, option, fallback=_UNSET):
        """
        Returns the value type-casted to boolean for specified option
        key.
        """
        return super().getboolean(self._section_name, option, fallback=fallback)


class ExceptionWithParser(Exception):
    def __init__(self, parser, message):
        self.parser = parser
        self.message = message
        super().__init__(message)


class CustomSubParser(argparse.ArgumentParser):
    """
    Workaround for exit_on_error=False not applying to:
    "error: the following arguments are required"

    <https://github.com/python/cpython/issues/103498>
    """
    def error(self, message):
        if not self.exit_on_error:
            raise ExceptionWithParser(self, message)

        super().error(message)


class Chroot:
    def __init__(self, new_root):
        self.new_root = new_root
        self.old_root = None
        self.initial_cwd = None


    def __enter__(self):
        self.old_root = os.open('/', os.O_PATH)
        self.initial_cwd = Path.cwd().absolute()
        os.chdir(self.new_root)
        os.chroot('.')


    def __exit__(self, exc_type, exc_value, traceback):
        os.chdir(self.old_root)
        os.chroot('.')
        os.close(self.old_root)
        os.chdir(self.initial_cwd)


class Message:
    STYLES = {
        'blue': '\033[94m',
        'bold': '\033[1m',
        'clear': '\033[0m',
        'green': '\033[92m',
        'magenta': '\033[95m',
        'red': '\033[91m',
        'underline': '\033[4m',
        'yellow': '\033[93m',
    }

    DISCLAIMER = f"""{STYLES['yellow']}{STYLES['bold']}{__disclaimer__}{STYLES['clear']}\n"""

    @staticmethod
    def get_styled(text, color=None, is_bold=False, is_underline=False, is_clear=True):
        # Colors are only allowed for an interactive TTY
        is_tty = sys.stdout.isatty()

        color = Message.STYLES[color] if is_tty and color in Message.STYLES else ''
        bold = Message.STYLES['bold'] if is_tty and is_bold else ''
        underline = Message.STYLES['underline'] if is_tty and is_underline else ''
        clear = Message.STYLES['clear'] if is_tty and is_clear else ''

        return f'{color}{bold}{underline}{text}{clear}'


    @staticmethod
    def getCheckOrTrue():
        return Message.get_styled('\u2714' if sys.stdout.isatty() else 'True', 'green')


    @staticmethod
    def getXOrFalse():
        return Message.get_styled('\u2717' if sys.stdout.isatty() else 'False', 'red')


    @staticmethod
    def eprint(error='', is_bold=False):
        """
        Print to stderr.
        """
        print(Message.get_styled(error, 'red', is_bold), file=sys.stderr)


    @staticmethod
    def dprint(text, is_error=False, color=None, is_bold=False, is_underline=False, is_clear=True):
        """
        Print to console with dedentation.
        """
        text = dedent(text)
        text = Message.get_styled(text, color, is_bold, is_underline, is_clear)

        if is_error:
            Message.eprint(text)
            return

        print(text)


    @staticmethod
    def fail(error):
        """
        Print to stderr and exit.
        """
        Message.eprint(error)
        sys.exit(1)


    @staticmethod
    def confirm(question, default=None):
        """
        Ask user a yes/no question.
        """
        hint = '[Y/n]' if default == 'y' else '[y/n]'
        hint = '[y/N]' if default == 'n' else hint

        while True:
            user_input = input(Message.get_styled(f'{question} {hint} ', 'green')) or default

            if user_input.lower() in ['y', 'n']:
                return user_input.lower() == 'y'

            Message.eprint('Invalid input. Please type "y" for yes or "n" for no and press enter.')


    @staticmethod
    def input_with_default(prompt, default):
        """
        Ask user for input with a default value already provided.
        """
        readline.set_startup_hook(lambda: readline.insert_text(default))

        try:
            return input(Message.get_styled(prompt, 'green'))
        finally:
            readline.set_startup_hook()


class System:
    MULTIARCH_ROOT_PATH = '/usr/lib/x86_64-linux-gnu'
    SYSEXT_PATH = '/usr/share/truenas/sysext-extensions'
    VERSION_GOLDEYE = '25.10'

    @staticmethod
    def get_truenas_version():
        """
        Returns the TrueNAS SemVer version that's currently installed.
        """
        os_version = Path('/etc/version')

        if not os_version.exists():
            Message.fail(f'Failed to determine TrueNAS because "/etc/version" is missing')

        os_version = os_version.read_text()

        if not os_version:
            Message.fail('Failed to determine TrueNAS version')

        return os_version


    @staticmethod
    def get_jail_os_info(jail_name):
        os_info = {}

        with Chroot(System.get_jail_rootfs_path(jail_name)):
            # Use chroot to correctly resolve os-release symlink (for
            # NixOS)
            for os_release in ['/etc/os-release', '/usr/lib/os-release']:
                try:
                    os_release = Path(os_release).read_text('utf-8')
                    os_release = csv.reader(os_release.splitlines(), delimiter='=')
                    os_info = dict(os_release)
                    break
                except (OSError, FileNotFoundError, PermissionError, UnicodeDecodeError):
                    # Ignore failure and just continue
                    pass

        return os_info


    @staticmethod
    def get_text_editor():
        def get_from_environ(key):
            if editor := os.environ.get(key):
                return shutil.which(editor)

            return None

        return (get_from_environ('VISUAL')
            or get_from_environ('EDITOR')
            or shutil.which('editor')
            or shutil.which('/usr/bin/editor')
            or 'nano'
        )


    @staticmethod
    def get_mount_point(path):
        """
        Return the mount point on which the given path resides.
        """
        path = path.resolve()

        while not path.is_mount():
            path = path.parent

        return path


    @staticmethod
    def get_relative_path_in_jailmaker_dir(absolute_path):
        return absolute_path.relative_to(Jailmaker.SCRIPT_DIR_PATH)


    @staticmethod
    def get_jail_path(jail_name):
        return Jailmaker.JAILS_DIR_PATH / jail_name


    @staticmethod
    def get_jail_config_path(jail_name):
        return System.get_jail_path(jail_name) / Jail.JAIL_CONFIG_NAME


    @staticmethod
    def get_jail_rootfs_path(jail_name):
        return System.get_jail_path(jail_name) /  Jail.JAIL_ROOTFS_NAME


    @staticmethod
    def get_zfs_dataset(path):
        """
        Get ZFS dataset path.
        """
        def _clean_field(field):
            # Restore spaces that were encoded
            #
            # <https://github.com/openzfs/zfs/issues/11182>
            return field.replace('\\040', ' ')

        path = str(path.resolve())
        mounts = Path('/proc/mounts')

        with mounts.open('r') as f:
            for line in f:
                fields = line.split()
                relative_path = fields[0]
                absolute_path = fields[1]
                fs_type = fields[2]

                if 'zfs' == fs_type and path == _clean_field(absolute_path):
                    return _clean_field(relative_path)

        return ''


    @staticmethod
    def get_zfs_base_path():
        """
        Get ZFS dataset path for Jailmaker directory/dataset.
        """
        zfs_base_path = System.get_zfs_dataset(Jailmaker.SCRIPT_DIR_PATH)

        if not zfs_base_path:
            Message.fail('Failed to get dataset path for Jailmaker directory/dataset.')

        return Path(zfs_base_path)


    @staticmethod
    def create_zfs_dataset(absolute_path):
        """
        Create a ZFS dataset inside the Jailmaker directory/dataset at
        the provided absolute path.

        Examples:
        - /mnt/mypool/jailmaker/jails
        - /mnt/mypool/jailmaker/jails/newjail
        """
        relative_path = System.get_relative_path_in_jailmaker_dir(absolute_path)
        dataset_to_create = System.get_zfs_base_path() / relative_path

        print(f'Creating ZFS Dataset "{dataset_to_create}"')
        print()

        # subprocess.CalledProcessError will be caught by create_jail()
        subprocess.run(['zfs', 'create', dataset_to_create], check=True)


    @staticmethod
    def remove_zfs_dataset(jail_path):
        """
        Remove a ZFS dataset inside the Jailmaker directory/dataset at the
        provided absolute path.

        Example: /mnt/mypool/jailmaker/jails/oldjail
        """
        relative_path = System.get_relative_path_in_jailmaker_dir(jail_path)
        dataset_to_remove = System.get_zfs_base_path() / relative_path

        Message.eprint(f'Removing ZFS Dataset "{dataset_to_remove}"...')

        try:
            zfs_destroy = ['zfs', 'destroy', '-r', dataset_to_remove]
            subprocess.run(zfs_destroy, capture_output=True, check=True)
        except subprocess.CalledProcessError:
            return False

        return True


    @staticmethod
    def rename_zfs_dataset(old_jail_path, new_jail_path):
        """
        Renames a ZFS dataset inside the Jailmaker directory/dataset to
        a new name.

        Example: /mnt/mypool/jailmaker/jails/oldjail to
        /mnt/mypool/jailmaker/jails/newjail
        """
        Message.eprint(f'Renaming ZFS Dataset "{old_jail_path}" to "{new_jail_path}"...')

        try:
            zfs_rename = ['zfs', 'rename', old_jail_path, new_jail_path]
            subprocess.run(zfs_rename, capture_output=True, check=True)
        except subprocess.CalledProcessError:
            return False

        return True


    @staticmethod
    def toggle_system_resources_dataset(is_editable):
        """
        Toggles the TrueNAS Unix System Resources (/usr) dataset to be
        editable or read-only.
        """
        try:
            zfs_list = 'zfs list -H -o name /usr'
            zfs_list = subprocess.run(zfs_list, check=True, shell=True, capture_output=True)

            try:
                readonly = 'off' if is_editable else 'on'
                usr_dataset = zfs_list.stdout.decode().strip()

                subprocess.run(['zfs', 'set', f'readonly={readonly}', usr_dataset], check=True)
            except subprocess.CalledProcessError as e:
                action = 'editable' if is_editable else 'read-only'
                Message.fail(f'Failed to toggle /usr dataset to {action}: {e}')

        except subprocess.CalledProcessError as e:
            Message.fail(f'Failed to get /usr dataset: {e}')


    @staticmethod
    def toggle_nvidia_drivers_setting(is_enable):
        """
        Enables/disables the "Install NVIDIA Drivers" configuration
        setting.
        """
        # Just continue if the driver is already installed
        if is_enable and shutil.which('nvidia-smi'):
            return

        try:
            true_or_false = 'true' if is_enable else 'false'
            setting_json = f'{{ "nvidia": {true_or_false} }}'
            midclt = f"midclt call docker.update '{setting_json}'"

            subprocess.run(midclt, check=True, shell=True, stdout=subprocess.DEVNULL)
        except subprocess.CalledProcessError as e:
            enable_or_disable = 'enable' if is_enable else 'disable'
            Message.fail(f'Failed to {enable_or_disable} the "Install NVIDIA Drivers" setting: {e}')

        # Wait for the change to take effect
        time.sleep(1)


class Downloader:
    def __init__(self, url, save_path):
        self._url = url
        self._save_path = save_path


    @staticmethod
    def _validate_sha256(file_path, digest):
        """
        Validates if a file matches a sha256 digest.
        """
        file_hash = None

        try:
            with file_path.open('rb') as f:
                file_hash = hashlib.sha256(f.read()).hexdigest()
        except FileNotFoundError:
            return False

        return file_hash and file_hash == digest


    def get(self, is_show_progress=False):
        """
        Downloads a file using wget instead of the urllib library to
        have the ability to display a progress bar without extra logic
        to handle chunked data. Also, urllib.request.urlretrieve()
        doesn't pass a User Agent, which could cause some downloads to
        fail. This will also fall back to using the requests library in
        the event wget isn't installed on the system.
        """
        try:
            wget = [
                'wget',
                '-q',
                '--show-progress' if is_show_progress else '',
                self._url,
                '-O',
                self._save_path
            ]

            subprocess.run(wget, check=True)
        except subprocess.CalledProcessError:
            # Falling back to requests.get() and without a progress bar
            file = requests.get(self._url, stream=True)

            with open(self._save_path, 'wb') as fp:
                for chunk in file.iter_content(chunk_size=4096):
                    if not chunk:
                        continue

                    fp.write(chunk)

            if not (self._save_path.exists() and self._save_path.stat().st_size > 0):
                return False

        return True


    def get_and_validate(self, digest, is_show_progress=False):
        """
        Downloads a file, then validates its authenticity.
        """
        try:
            # Remove the file if not owned by root, so it can be
            # downloaded again
            if self._save_path.stat().st_uid != 0:
                self._save_path.unlink()
        except FileNotFoundError:
            pass

        if not self._validate_sha256(self._save_path, digest):
            if not (self.get(is_show_progress)
                and self._validate_sha256(self._save_path, digest)
            ):
                return False

        self._save_path.chmod(0o700)
        return True


class LXC:
    DOWNLOAD_SCRIPT_DIGEST = '645ba65a8846a2f402fc8bd870029b95fbcd3128e3046cd55642d577652cb0a0'
    DOWNLOAD_SCRIPT_URL = 'https://raw.githubusercontent.com/Jip-Hop/lxc/b24d2d45b3875b013131b480e61c93b6fb8ea70c/templates/lxc-download.in'

    @staticmethod
    def get_images(
        jail_name=None,
        jail_path=None,
        jail_rootfs_path=None,
        distro=None,
        release=None,
        is_cloud_variant=False,
        is_return=False
    ):
        """
        Fetches the Jip-Hop LXC download script and executes it to
        return a list available images to create Jails from.
        """
        arch = 'amd64'
        lxc_dir = Path(f'{Jailmaker.SCRIPT_DIR_PATH}/.lxc')
        lxc_cache = lxc_dir / 'cache'
        lxc_download_script = lxc_dir / 'lxc-download.sh'
        env_vars = {'LXC_CACHE_PATH': str(lxc_cache)}

        # Create the LXC directories when needed
        lxc_dir.mkdir(parents=True, exist_ok=True)
        lxc_dir.chmod(0o755)

        lxc_cache.mkdir(parents=True, exist_ok=True)
        lxc_cache.chmod(0o755)

        # Get the LXC download script if not present locally (or when
        # the hash doesn't match)
        downloader = Downloader(LXC.DOWNLOAD_SCRIPT_URL, lxc_download_script)

        if not downloader.get_and_validate(LXC.DOWNLOAD_SCRIPT_DIGEST):
            if is_return:
                return None

            Message.eprint('Downloaded script has unexpected contents. Aborting...')
            return 1

        lxc_cloud_variant = ['--variant=cloud'] if is_cloud_variant else []

        if is_return or None in [jail_name, jail_path, jail_rootfs_path, distro, release]:
            # List images
            lxc_download = [lxc_download_script, '--list', f'--arch={arch}'] + lxc_cloud_variant
            lxc_list = subprocess.Popen(lxc_download, stdout=subprocess.PIPE, env=env_vars)
            distros = {}

            for line in iter(lxc_list.stdout.readline, b''):
                line = line.decode().strip()

                # Filter out the known incompatible distros
                exclude = r'^(alpine|amazonlinux|busybox|devuan|funtoo|openwrt|plamo|voidlinux)\s'

                if not re.match(exclude, line):
                    print(line)

                    if line and not line.startswith(('---', 'DIST', 'Downloading')):
                        row = line.split()
                        distro = row[0]
                        release = row[1]

                        if distro not in distros:
                            distros[distro] = []

                        distros[distro].append(release)

            return distros if is_return else lxc_list.wait()

        try:
            lxc_download = [
                lxc_download_script,
                f'--name={jail_name}',
                f'--path={jail_path}',
                f'--rootfs={jail_rootfs_path}',
                f'--arch={arch}',
                f'--dist={distro}',
                f'--release={release}',
            ]

            subprocess.run(lxc_download + lxc_cloud_variant, check=True, env=env_vars)
        except subprocess.CalledProcessError as e:
            if is_return:
                return None

            Message.eprint('Failed to build the list of available images. Aborting...')
            return e.returncode

        return None if is_return else 0


class GPU:
    @staticmethod
    def intel_fail(error_msg):
        """
        Print custom Intel error to stderr and exit.
        """
        extra_msg = 'disable the "gpu_passthrough_intel" setting if the problem persists'
        Message.fail(f'ERROR: {error_msg}; {extra_msg}.')

    @staticmethod
    def nvidia_fail(error_msg):
        """
        Print custom NVIDIA error to stderr and exit.
        """
        extra_msg = 'disable the "gpu_passthrough_nvidia" setting if the problem persists'
        Message.fail(f'ERROR: {error_msg}; {extra_msg}.')


    @staticmethod
    def test_intel_driver():
        """
        Runs "intel_gpu_frequency" to test the Intel driver, to make
        sure an actual Intel GPU exists and that the driver is
        installed.
        """
        try:
            subprocess.run(
                'intel_gpu_frequency',
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
        except subprocess.CalledProcessError as e:
            GPU.intel_fail(f'Failed to test Intel driver using intel_gpu_frequency: {e}')


    @staticmethod
    def run_nvidia_smi_command(nvidia_smi_args, is_output=False):
        """
        Runs the NVIDIA System Management Interface program

        <https://docs.nvidia.com/deploy/nvidia-smi/index.html>
        """
        return subprocess.run(['nvidia-smi'] + nvidia_smi_args, check=True, capture_output=is_output)


    @staticmethod
    def get_nvidia_smi_response(nvidia_smi_args):
        """
        Runs the NVIDIA System Management Interface program and returns
        the response

        <https://docs.nvidia.com/deploy/nvidia-smi/index.html>
        """
        smi = GPU.run_nvidia_smi_command(nvidia_smi_args, True)

        return smi.stdout.decode().strip()


    @staticmethod
    def test_nvidia_driver():
        """
        Runs "nvidia-smi" to test the NVIDIA driver, which needs to run
        successfully, otherwise "nvidia-container-cli list" will fail as
        well.
        """
        try:
            GPU.run_nvidia_smi_command(['-f', '/dev/null'])
        except subprocess.CalledProcessError as e:
            GPU.nvidia_fail(f'Failed to test NVIDIA driver using nvidia-smi: {e}')


    @staticmethod
    def test_nvidia_gpu_exists():
        """
        Does the system actually have an NVIDIA GPU installed?
        """
        lspci = 'lspci -k | grep -E "VGA|3D|Display" | grep -i nvidia'
        lspci = subprocess.run(lspci, shell=True, capture_output=True)

        if not lspci.stdout.decode().strip():
            Message.eprint('No NVIDIA GPU detected')
            return False

        if lspci.stderr:
            Message.eprint(lspci.stderr.decode())
            return False

        return True


    @staticmethod
    def is_nvidia_proprietary_driver_required():
        """
        Does the NVIDIA Proprietary driver need to be installed? The
        NVIDIA Open Kernel driver is only applicable to Turing models
        and newer. This is determined by checking if the GPU's Compute
        Capability is 7.5 or higher. Anything less than this value will
        require the NVIDIA Open Kernel driver to be replaced with the
        Proprietary driver on TrueNAS CE Goldeye (25.10) and newer.

        <https://developer.nvidia.com/blog/nvidia-releases-open-source-gpu-kernel-modules/#which_gpus_are_supported_by_open_gpu_kernel_modules>
        <https://github.com/NVIDIA/open-gpu-kernel-modules?tab=readme-ov-file#compatible-gpus>
        <https://docs.nvidia.com/cuda/archive/12.6.2/cuda-c-programming-guide/index.html#compute-capability>
        <https://developer.nvidia.com/cuda/gpus>
        <https://leimao.github.io/blog/NVIDIA-GPU-Compute-Capability>
        """
        # Short-circuit because TrueNAS CE versions below Goldeye
        # already include the NVIDIA Proprietary driver
        if parse_version(System.get_truenas_version()) < parse_version(System.VERSION_GOLDEYE):
            return False

        # Was the Open Kernel driver already replaced with the
        # Proprietary driver?
        if not GPU.is_nvidia_open_driver_installed():
            return False

        compute_capability = None

        try:
            nvidia_smi_args = ['--query-gpu=compute_cap', '--format=csv,noheader']
            compute_capability = GPU.get_nvidia_smi_response(nvidia_smi_args)
        except subprocess.CalledProcessError as e:
            GPU.nvidia_fail(f'Failed to determine NVIDIA Compute Capability: {e}')

        return compute_capability and float(compute_capability) < 7.5


    @staticmethod
    def get_nvidia_driver_version(is_verbose=False):
        if is_verbose:
            driver_version_file = Path('/proc/driver/nvidia/version')

            if not driver_version_file.exists():
                GPU.nvidia_fail('NVIDIA driver missing')

            return driver_version_file.read_text()

        driver_version = None

        try:
            nvidia_smi_args = ['--query-gpu=driver_version','--format=csv,noheader']
            driver_version = GPU.get_nvidia_smi_response(nvidia_smi_args)
        except subprocess.CalledProcessError as e:
            GPU.nvidia_fail(f'Failed to determine NVIDIA driver version: {e}')

        return driver_version


    @staticmethod
    def is_nvidia_open_driver_installed():
        """
        Is the NVIDIA Open Kernel driver installed?
        """
        return 'Open Kernel' in GPU.get_nvidia_driver_version(True)


    @staticmethod
    def get_nvidia_open_driver_backup_file():
        """
        Returns the NVIDIA Open Kernel driver backup file as a Path
        object.
        """
        os_version = System.get_truenas_version()

        return Path(f'{System.SYSEXT_PATH}/nvidia-open-truenas-{os_version}.raw')


    @staticmethod
    def get_nvidia_proprietary_driver_file():
        """
        Returns the NVIDIA Proprietary driver file as a Path object.
        """
        return Path(f'{System.SYSEXT_PATH}/nvidia.raw')


    @staticmethod
    def install_nvidia_modules():
        """
        Loads the NVIDIA Unified Virtual Memory kernel module, which
        will automatically load all other modules that are needed.
        """
        nvidia_uvm = 'nvidia-current-uvm'

        try:
            subprocess.run(['modinfo', nvidia_uvm], check=True, capture_output=True)
        except subprocess.CalledProcessError:
            nvidia_uvm = 'nvidia-uvm'

            try:
                subprocess.run(['modinfo', nvidia_uvm], check=True, capture_output=True)
            except subprocess.CalledProcessError as e:
                GPU.nvidia_fail(f'Failed to identify NVIDIA Unified Virtual Memory module: {e}')

        try:
            subprocess.run(['modprobe', nvidia_uvm], check=True)
        except subprocess.CalledProcessError as e:
            GPU.nvidia_fail(f'Failed to load NVIDIA Unified Virtual Memory module: {e}')


    @staticmethod
    def uninstall_nvidia_modules():
        """
        Uninstalls all NVIDIA kernel modules.
        """
        nvidia_uvm = 'nvidia-current-uvm'

        try:
            subprocess.run(['modinfo', nvidia_uvm], check=True, capture_output=True)
        except subprocess.CalledProcessError:
            nvidia_uvm = 'nvidia-uvm'

            try:
                subprocess.run(['modinfo', nvidia_uvm], check=True, capture_output=True)
            except subprocess.CalledProcessError as e:
                GPU.nvidia_fail(f'Failed to identify NVIDIA Unified Virtual Memory module: {e}')

        # Persistence mode MUST be disabled in order to remove the
        # NVIDIA Modeset module while ignoring errors
        subprocess.run(['pkill', '-f', 'nvidia-persistenced'], stderr=subprocess.DEVNULL)
        time.sleep(1)

        try:
            modprobe = f'modprobe -r {nvidia_uvm} nvidia-drm nvidia-modeset nvidia'
            subprocess.run(modprobe, check=True, shell=True)
        except subprocess.CalledProcessError as e:
            GPU.nvidia_fail(f'Failed to remove one or more NVIDIA kernel modules: {e}')


    @staticmethod
    def delete_old_nvidia_open_driver_backups():
        """
        Deletes old NVIDIA Open Kernel driver backup(s) whenever TrueNAS
        gets upgraded because the Proprietary driver will get replaced
        with the latest Open Kernel driver.
        """
        sysext_dir = Path(System.SYSEXT_PATH)

        for back_up_file in list(sysext_dir.glob('nvidia-open-truenas*.raw')):
            ext_version = re.search(r'nvidia-open-truenas-([\d.]+).raw', str(back_up_file))
            ext_version = ext_version.group(1) if ext_version else None

            if ext_version and parse_version(ext_version) == parse_version(System.get_truenas_version()):
                continue

            back_up_file.unlink()


    @staticmethod
    def download_nvidia_proprietary_driver():
        """
        Downloads the NVIDIA Proprietary driver when applicable.

        <https://github.com/zzzhouuu/truenas-nvidia-drivers>
        <https://truenas-drivers.zhouyou.info/index.html>
        <https://forums.truenas.com/t/nvidia-kernel-module-change-in-truenas-25-10-what-this-means-for-you/51070>
        <https://forums.truenas.com/t/nvidia-compatible-driver-test-for-truenas-25-10-goldeye/53395>
        <https://www.reddit.com/r/truenas/comments/1rn9hom/running_a_legacy_nvidia_gpu_gtx_1070_on_truenas>
        """
        os_version = System.get_truenas_version()
        base_driver_url = 'https://truenas-drivers.zhouyou.info'
        driver_url = f'{base_driver_url}/{os_version}/nvidia.raw'
        checksum_url = f'{base_driver_url}/{os_version}/nvidia.raw.sha256'
        driver_file = Path('/tmp/nvidia.raw')
        checksum_file = Path('/tmp/nvidia.raw.sha256')

        downloader = Downloader(checksum_url, checksum_file)

        if not downloader.get():
            GPU.nvidia_fail('Failed to download the NVIDIA Proprietary driver checksum')

        downloader = Downloader(driver_url, driver_file)
        digest = checksum_file.read_text().strip()
        checksum_file.unlink(missing_ok=True)

        # Validate hash to ensure a successful download
        if not downloader.get_and_validate(digest, True):
            GPU.nvidia_fail('Failed to download the NVIDIA Proprietary driver system extension')

        return driver_file


    @staticmethod
    def install_nvidia_proprietary_driver():
        """
        Replaces the NVIDIA Open Kernel driver with the Proprietary
        driver when the GPU's compute capability is below 7.5, otherwise
        a check will be made to determine if the Proprietary driver
        needs to be upgraded due to TrueNAS CE being upgraded for
        versions 25.10 and higher.

        <https://github.com/zzzhouuu/truenas-nvidia-drivers>
        <https://truenas-drivers.zhouyou.info/index.html>
        <https://forums.truenas.com/t/nvidia-kernel-module-change-in-truenas-25-10-what-this-means-for-you/51070>
        <https://forums.truenas.com/t/nvidia-compatible-driver-test-for-truenas-25-10-goldeye/53395>
        <https://www.reddit.com/r/truenas/comments/1rn9hom/running_a_legacy_nvidia_gpu_gtx_1070_on_truenas>
        """
        # Was the NVIDIA Open Kernel driver already replaced with the
        # NVIDIA Proprietary driver?
        if not GPU.is_nvidia_open_driver_installed():
            return

        # Delete old backups to clear up space before proceeding with
        # installing the latest Proprietary driver
        GPU.delete_old_nvidia_open_driver_backups()

        driver_file = GPU.download_nvidia_proprietary_driver()

        # Temporarily disable the "Install NVIDIA Drivers" configuration
        # setting and uninstall the Open Kernel modules/driver
        GPU.uninstall_nvidia_modules()
        System.toggle_nvidia_drivers_setting(False)
        System.toggle_system_resources_dataset(True)

        is_installed = False
        installed_driver_file = GPU.get_nvidia_proprietary_driver_file()
        backup_driver_file = GPU.get_nvidia_open_driver_backup_file()

        try:
            # Backup the existing driver, but only if the backup doesn't
            # already exist to prevent the original from getting
            # clobbered
            if installed_driver_file.is_file() and not backup_driver_file.is_file():
                shutil.move(installed_driver_file, backup_driver_file)

            # Move the NVIDIA Proprietary driver while the /usr dataset
            # is editable
            is_installed = shutil.move(driver_file, installed_driver_file)
        except FileNotFoundError:
            GPU.nvidia_fail('Downloaded NVIDIA Proprietary driver does not exist')
        except (PermissionError, OSError, shutil.Error) as e:
            GPU.nvidia_fail(f'Failed to move the NVIDIA Proprietary driver: {e}')
        except Exception as e:
            GPU.nvidia_fail(f'Failure occurred while moving the NVIDIA Proprietary driver: {e}')
        finally:
            # Restore the existing driver on failure; otherwise delete
            # it since the driver could always be reinstalled manually
            if not is_installed and backup_driver_file.is_file():
                shutil.move(backup_driver_file, installed_driver_file)

        # Re-enable the "Install NVIDIA Drivers" configuration setting
        # to automatically merge the system extensions, then install the
        # modules
        System.toggle_system_resources_dataset(False)
        System.toggle_nvidia_drivers_setting(True)
        GPU.install_nvidia_modules()

        # If all has gone according to plan, the Open Kernel driver
        # should no longer be installed; if it is, then something went
        # wrong
        if GPU.is_nvidia_open_driver_installed():
            GPU.nvidia_fail('Failed to install the NVIDIA Proprietary driver')

        # Make sure "nvidia-smi" still works with the Proprietary driver
        GPU.test_nvidia_driver()


    @staticmethod
    def get_nvidia_persistence_mode():
        try:
            # Was persistence mode previously enabled?
            nvidia_smi_args = ['--query-gpu=persistence_mode', '--format=csv,noheader']
            return GPU.get_nvidia_smi_response(nvidia_smi_args)
        except subprocess.CalledProcessError as smi_error:
            GPU.nvidia_fail(f'Failed to determine NVIDIA Persistence Mode status: {smi_error}')

        return None


    @staticmethod
    def nvidia_proprietary_driver(**driver_options):
        """
        Installs or uninstalls the NVIDIA Proprietary Driver, or returns
        the installation status or version.
        """
        match driver_options.pop('action', None):
            case 'install':
                print()

                if parse_version(System.get_truenas_version()) < parse_version(System.VERSION_GOLDEYE):
                    print(Message.get_styled(
                        'NVIDIA Proprietary driver is already installed... nothing to do.',
                        'yellow'
                    ))

                    return 1

                if not GPU.test_nvidia_gpu_exists():
                    return 1

                # Replace the NVIDIA Open Kernel driver with the NVIDIA
                # Proprietary driver when applicable
                if not GPU.is_nvidia_open_driver_installed():
                    print(Message.get_styled(
                        'NVIDIA Proprietary driver is already installed... nothing to do.',
                        'yellow'
                    ))

                    return 0

                print('Installing the NVIDIA Proprietary driver...')

                # Make sure the "Install NVIDIA Drivers" configuration setting
                # is enabled, before installing the modules and driver
                System.toggle_nvidia_drivers_setting(True)
                GPU.install_nvidia_modules()
                GPU.install_nvidia_proprietary_driver()

                driver_version = GPU.get_nvidia_driver_version()
                success_msg = 'NVIDIA Proprietary Driver was installed successfully, but the version could not be determined.'

                if driver_version:
                    success_msg = f'NVIDIA Proprietary Driver "{driver_version}" was installed successfully.'

                print(success_msg)
                print()

            case 'uninstall':
                print()

                if GPU.is_nvidia_open_driver_installed():
                    print(Message.get_styled(
                        'NVIDIA Proprietary driver not installed... nothing to do.',
                        'yellow'
                    ))

                    return 0

                backup_driver_file = GPU.get_nvidia_open_driver_backup_file()

                if not backup_driver_file.is_file():
                    Message.eprint('NVIDIA Open Kernel driver missing.')
                    return 1

                print('Restoring the NVIDIA Open Kernel driver...')
                GPU.uninstall_nvidia_modules()
                System.toggle_nvidia_drivers_setting(False)
                System.toggle_system_resources_dataset(True)

                shutil.move(backup_driver_file, GPU.get_nvidia_proprietary_driver_file())

                System.toggle_system_resources_dataset(False)
                System.toggle_nvidia_drivers_setting(True)
                GPU.install_nvidia_modules()

                driver_version = GPU.get_nvidia_driver_version()
                success_msg = 'NVIDIA Open Kernel Driver was restored successfully, but the version could not be determined.'

                if driver_version:
                    success_msg = f'NVIDIA Open Kernel Driver "{driver_version}" was restored successfully.'

                print(success_msg)
                print()

            case 'status':
                is_proprietary = not GPU.is_nvidia_open_driver_installed()
                status = Message.get_styled('Yes', 'green') if is_proprietary else Message.get_styled('No', 'red')
                driver_version = GPU.get_nvidia_driver_version()

                persistence_mode = GPU.get_nvidia_persistence_mode()
                persistence_mode = Message.get_styled(persistence_mode, 'green' if persistence_mode == 'Enabled' else 'red')

                Message.dprint(
                    f"""
                    NVIDIA Proprietary Driver Installed? {status}
                    Driver Version: {driver_version}
                    Persistence Mode: {persistence_mode}
                    """
                )

            case 'version':
                print()
                print(GPU.get_nvidia_driver_version(True))

        return 0


    @staticmethod
    def enable_nvidia_persistence_mode():
        """
        Enables NVIDIA Persistence mode to avoid repetitively
        initializing the GPU, which will also ensure that the NVIDIA
        Modeset module gets created and initialized so that it can be
        bind mounted to the Jail.
        """
        try:
            subprocess.run(['nvidia-persistenced'], check=True, stderr=subprocess.DEVNULL)
        except subprocess.CalledProcessError as persistenced_error:
            persistence_mode = GPU.get_nvidia_persistence_mode()

            if persistence_mode and 'Enabled' not in persistence_mode:
                GPU.nvidia_fail(f'Failed to initialize "NVIDIA Persistence Mode": {persistenced_error}')


    @staticmethod
    def get_nvidia_driver_dependency_list(is_libraries=False):
        """
        Returns all the NVIDIA GPU dependencies that may need to be bind
        mounted to the Jail.
        """
        nvidia_container_cli = ['nvidia-container-cli', 'list']

        if is_libraries:
            nvidia_container_cli.append('--libraries')

        dependencies = ''

        try:
            dependencies = subprocess.run(nvidia_container_cli, check=True, capture_output=True)
        except subprocess.CalledProcessError as e:
            GPU.nvidia_fail(f'Failed to identify NVIDIA driver files: {e}')

        return dependencies and dependencies.stdout.decode().split('\n')


class Jail:
    JAIL_CONFIG_NAME = 'config'
    JAIL_ROOTFS_NAME = 'rootfs'

    def __init__(self, name=None):
        self._name = name
        self._return_code = 0


    @staticmethod
    def _is_name_available(name, is_warn=True):
        """
        Confirms if a Jail name is available for use.
        """
        if not System.get_jail_path(name).exists():
            return True

        if is_warn:
            print()
            print(Message.get_styled('Jail with this name "{name}" already exists.', 'yellow'))

        return False


    @staticmethod
    def _is_valid_name_or_hostname(name):
        """
        Confirms that the Jail name or hostname matches the required
        format.
        """
        if (isinstance(name, str)
            and re.match(r'^[.a-zA-Z0-9-]{1,64}$', name)
            and not name.startswith('.')
            and '..' not in name
        ):
            return True

        warning = Message.get_styled('WARNING: INVALID NAME', 'yellow', True)
        rules = Message.get_styled(
            """
            A valid name consists of:
            - allowed characters (alphanumeric, dash, dot)
            - no leading or trailing dots
            - no sequences of multiple dots
            - max 64 characters
            """,
            'red'
        )

        Message.dprint(
            f"""
            {warning}
            {rules}
            """.rstrip()
        )

        return False


    def _is_running(self):
        if not self._name:
            return False

        try:
            subprocess.run(['machinectl', 'show', self._name], check=True, capture_output=True)
        except subprocess.CalledProcessError:
            return False

        return True


    def _add_hook(self, systemd_run_extra_args, hook_command, hook_type):
        def _systemd_escape_path(file):
            """
            Escape path containing spaces, while properly handling
            backslashes in filenames.

            <https://manpages.debian.org/bookworm/systemd/systemd.syntax.7.en.html#QUOTING>
            <https://manpages.debian.org/bookworm/systemd/systemd.service.5.en.html#COMMAND_LINES>
            """
            file = map(lambda char: r'\s' if char == ' ' else '\\\\' if char == '\\' else char, str(file))

            return ''.join(file)



        if not hook_command:
            return

        # Run the command directly if it doesn't start with a shebang
        if not hook_command.startswith('#!'):
            systemd_run_extra_args += [f'--property={hook_type}={hook_command}']
            return

        # Otherwise write a script file and call that
        hook_file = (self._system_path / f'.{hook_type}').resolve()

        # Only write if contents are different
        if not hook_file.exists() or hook_file.read_text() != hook_command:
            print(hook_command.strip(), file=hook_file.open('w'))

        hook_file.chmod(0o700)
        systemd_run_extra_args += [f'--property={hook_type}={_systemd_escape_path(hook_file)}']


    def _set_system_path(self):
        self._system_path = System.get_jail_path(self._name)


    def _set_rootfs_path(self):
        self._rootfs_path = System.get_jail_rootfs_path(self._name)


    def _init_kill_event(self):
        self._kill_event = Event()


    def _kill(self):
        self._kill_event.set()


    def _is_killed(self):
        return self._kill_event.is_set()


    def _tail_cloud_init_log(self, is_cloud_init):
        if not is_cloud_init:
            self._kill()
            return

        cloud_init_output_file = self._rootfs_path / 'var/log/cloud-init-output.log'
        cloud_init_output_file.touch()
        cloud_init_output_file.chmod(0o640)

        with open(cloud_init_output_file, 'r') as fp:
            fp.seek(0)

            while not self._is_killed():
                line = fp.readline()

                if not line:
                    # Wait until something new comes in
                    time.sleep(0.2)
                    continue

                print(line.strip())


    def _start_jail(self, systemd_command):
        try:
            systemd_run = subprocess.run(systemd_command, check=True)
            self._return_code = systemd_run.returncode
        except subprocess.CalledProcessError as e:
            command = Message.get_styled(f'{Jailmaker.SCRIPT_NAME} edit {self._name}', 'magenta')

            Message.dprint(
                f"""
                Failed to start Jail {self._name}...
                In case of a config error, you may fix it with: {command}
                """,
                True
            )

            self._return_code = e.returncode


    def _exec_command(self, cmd_and_args):
        """
        Executes a command in the Jail with given name.
        """
        systemd_run = [
            'systemd-run',
            '--machine',
            self._name,
            '--quiet',
            '--pipe',
            '--wait',
            '--collect',
            '--service-type=exec',
            *cmd_and_args,
        ]

        try:
            systemd_run = subprocess.run(systemd_run, check=True)
        except subprocess.CalledProcessError as e:
            raise e

        return systemd_run


    def _run_initial_setup(self, initial_setup):
        """
        Handles the initial setup after Jail is up and running (for the
        first time from a config template)
        """
        if not initial_setup:
            return

        if not initial_setup.startswith('#!'):
            initial_setup = f'#!/bin/sh\n{initial_setup}'

        with tempfile.NamedTemporaryFile(
            mode='w+t',
            prefix='jlmkr-initial-setup.',
            dir=self._rootfs_path,
            delete=False
        ) as initial_setup_file:
            # Write a script file to call during initial setup
            initial_setup_file.write(initial_setup)

        initial_setup_file_name = Path(initial_setup_file.name).name

        initial_setup_file_host_path = Path(initial_setup_file.name).resolve()
        initial_setup_file_host_path.chmod(0o700)

        print(f'About to run the initial setup script: {initial_setup_file_name}.')

        try:
            systemd_run = [
                '--',
                'systemd-run',
                f'--unit={initial_setup_file_name}',
                '--quiet',
                '--pipe',
                '--wait',
                '--service-type=exec',
                '--property=After=network-online.target',
                '--property=Wants=network-online.target',
                f'/{initial_setup_file_name}',
            ]

            systemd_run = self._exec_command(systemd_run)
        except subprocess.CalledProcessError as e:
            Message.eprint('Tried to run the following commands inside the Jail:')
            Message.eprint(initial_setup)
            Message.eprint()
            Message.eprint('Failed to run initial setup...', True)
            Message.eprint(f'You may want to manually run /{initial_setup_file_name} inside the Jail for debugging purposes.')
            Message.eprint('Or stop and remove the Jail and try again.')

            self._return_code = e.returncode
            return

        self._return_code = systemd_run.returncode

        # Clean up the initial_setup_file_host_path
        Path(initial_setup_file_host_path).unlink(missing_ok=True)
        print()
        print(f'Done with initial setup of Jail {self._name}!')
        print()


    def _init_config(self):
        self._config = KeyValueParser()
        self._config.init_defaults()


    def _passthrough_intel(self, systemd_nspawn_extra_args):
        """
        Enables Intel GPU passthrough from the host to the Jail.
        """
        if not self._config.my_getboolean('gpu_passthrough_intel'):
            return

        # Does the system actually have an Intel GPU installed?
        lspci = 'lspci -k | grep -E "VGA|3D|Display" | grep -i intel'
        lspci = subprocess.run(lspci, shell=True, capture_output=True)

        if not lspci.stdout.decode().strip():
            GPU.intel_fail('No Intel GPU detected')
        if lspci.stderr:
            GPU.intel_fail(lspci.stderr.decode())

        dri_path = Path('/dev/dri')

        if not dri_path.exists():
            GPU.intel_fail('No Intel GPU detected')

        # This will fail when an Intel GPU wasn't detected or there's a
        # problem with the Intel driver. An additional test may be
        # performed inside the Jail by executing the following commands:
        #
        # $ sudo install ffmpeg
        # $ curl -o bunny.mp4 https://www.w3schools.com/html/mov_bbb.mp4
        # $ ffmpeg -hwaccel vaapi -hwaccel_device /dev/dri/renderD128 -hwaccel_output_format vaapi -i bunny.mp4 -f null - && echo 'SUCCESS!'
        GPU.test_intel_driver()

        systemd_nspawn_extra_args.append(f'--bind={dri_path}')


    def _passthrough_nvidia(self, systemd_nspawn_extra_args):
        """
        Enables NVIDIA GPU passthrough from the host to the Jail.
        """
        jail_rootfs_path = System.get_jail_rootfs_path(self._name)
        ld_config_file = jail_rootfs_path / f'etc/ld.so.conf.d/{Jailmaker.SHORTNAME}-nvidia.conf'

        # Should the config file be deleted, if it was created when
        # passthrough was previously enabled?
        if not self._config.my_getboolean('gpu_passthrough_nvidia'):
            print('Deleting the dynamic libraries config file')
            ld_config_file.unlink(missing_ok=True)
            return

        if not GPU.test_nvidia_gpu_exists():
            sys.exit(1)

        # Make sure the "Install NVIDIA Drivers" configuration setting
        # is enabled, then install the modules and driver
        System.toggle_nvidia_drivers_setting(True)
        GPU.install_nvidia_modules()
        GPU.test_nvidia_driver()

        # Replace the NVIDIA Open Kernel driver with the NVIDIA
        # Proprietary driver when applicable
        if GPU.is_nvidia_proprietary_driver_required():
            GPU.install_nvidia_proprietary_driver()

        # Enable Persistence mode to ensure that the NVIDIA Modeset
        # module gets installed and to avoid repetitive GPU
        # initialization
        GPU.enable_nvidia_persistence_mode()

        # Get list of libraries
        nvidia_libraries = GPU.get_nvidia_driver_dependency_list(True)
        nvidia_libraries = set([x for x in nvidia_libraries if x])

        # Get full list of files, excluding library files
        nvidia_files = GPU.get_nvidia_driver_dependency_list()
        nvidia_files = list(set([x for x in nvidia_files if x]) ^ nvidia_libraries)

        # Ensure "nvidia-smi" is included just in case it wasn't
        # included in the list returned by "nvidia-container-cli"; if
        # there's a duplicate, it will automatically be excluded
        # downstream
        nvidia_files.append('/usr/bin/nvidia-smi')

        # Because TrueNAS CE Goldeye replaced the NVIDIA Proprietary
        # driver with the NVIDIA Open Kernel driver, the library files,
        # devices, modules, etc. all need to be bind mounted, especially
        # those that exist directly in the root Multiarch directory
        nvidia_mounts = set()
        library_directories = set()

        for file_path in nvidia_files:
            if not Path(file_path).exists():
                # Exclude files that don't exist
                print(f"Skipped mounting {file_path}, it doesn't exist on the host...")
                continue

            # All files except for devices should be read-only
            bind_type = 'bind' if file_path.startswith('/dev/') else 'bind-ro'
            nvidia_mounts.add(f'--{bind_type}={file_path}')

        # Add library files that are directly in the root Multiarch
        # directory to the list of NVIDIA bind mounts because the
        # Multiarch directory MUST NOT be bind mounted to avoid it from
        # getting clobbered in the Jail
        for file_path in nvidia_libraries:
            if not Path(file_path).exists():
                # Exclude files that don't exist
                print(f"Skipped mounting {file_path}, it doesn't exist on the host...")
                continue

            parent_dir = str(Path(file_path).parent)

            if parent_dir == System.MULTIARCH_ROOT_PATH:
                # Mount library files that are directly in the root
                # Multiarch path
                nvidia_mounts.add(f'--bind-ro={file_path}')
                continue

            nvidia_mounts.add(f'--bind-ro={parent_dir}')
            library_directories.add(parent_dir)

        nvidia_mounts = list(nvidia_mounts)
        nvidia_mounts.sort()

        # Does the parent directory exist for config file?
        if not ld_config_file.parent.exists():
            GPU.nvidia_fail(f'ld.so.conf.d directory is missing inside "{self._name}"')

        if library_directories:
            print('\n'.join(x for x in library_directories), file=ld_config_file.open('w'))

            # Run ldconfig inside systemd-nspawn Jail with the NVIDIA
            # mounts to ensure that the libraries get linked dynamically
            #
            # NOTE: The following can only be executed while the Jail is
            # NOT running, which is why exec_jail() cannot be used here.
            # An assumption is being made that the Jail is down and will
            # be brought up automatically/manually downstream. This is
            # why "systemd-nspawn" is being used instead of
            # "systemd-run".
            try:
                systemd_nspawn = [
                    'systemd-nspawn',
                    '--quiet',
                    f'--machine={self._name}',
                    f'--directory={jail_rootfs_path}',
                    *nvidia_mounts,
                    'ldconfig',
                ]

                subprocess.run(systemd_nspawn, check=True)
            except subprocess.CalledProcessError as e:
                GPU.nvidia_fail(f'Failed to run ldconfig inside "{self._name}": {e}')

        systemd_nspawn_extra_args += nvidia_mounts


    def _init_config_from_template(self, config_path, is_interactive):
        """
        Reads the config options from either STDIN, from a config
        template stored in a file, or from an interactive session with a
        text editor. The options read will replace the default options.
        """
        if config_path:
            # Read and initialize from STDIN
            if config_path == '-':
                print('Reading options from config template entered via STDIN.')
                print(Message.get_styled(
                    'Enter the config options on a new line, then press CTRL+D when done.',
                    'green'
                ))

                self._config.my_read_string(sys.stdin.read())

                print('Options read from STDIN successful.')
                return

            # Read and initialize from file
            print(f'Reading options from config template: {config_path}.')

            if not self._config.my_read(config_path):
                Message.fail(f'Failed to read config template {config_path}. Exiting!')

            print('Options read from file successful.')
            return

        question = 'Do you wish to create a Jail from a config template?'

        if not (is_interactive and Message.confirm(question, 'n')):
            print('No config template to read from... continuing...')
            return

        # Read and initialize from interactive text editor
        print('Reading options from config template entered via interactive text editor.')

        Message.dprint(
            """
            A text editor will open so you can provide the config template.
    
            1. Please copy your config
            2. Paste it into the text editor
            3. Save and close the text editor
            """
        )

        input(Message.get_styled('Press Enter to open the text editor.', 'green'))

        with tempfile.NamedTemporaryFile(mode='w+t') as fp:
            subprocess.call([System.get_text_editor(), fp.name])

            fp.seek(0)
            self._config.my_read_file(fp)

            print('Options read from text editor successful.')


    def _init_config_from_cli(self, create_options):
        """
        Reads the config options from the CLI arguments. The values read
        will replace the default options.
        """
        is_user_override = False
        is_start_now = create_options.pop('start', False)
        initial_setup_timeout = create_options.pop('timeout', None)
        is_cli_cloud_variant = create_options.get('cloud') is not None
        is_cli_distro = create_options.get('distro') is not None
        is_cli_release = create_options.get('release') is not None

        if initial_setup_timeout:
            self._config.my_set('initial_setup_timeout', initial_setup_timeout)

        if is_cli_distro and not is_cli_release:
            Message.fail('You must specify the --release when using --distro.')
        if is_cli_release and not is_cli_distro:
            Message.fail('You must specify the --distro when using --release.')
        if is_cli_cloud_variant and not (is_cli_release and is_cli_release):
            Message.fail('You must specify the --distro and --release when using --cloud.')

        options = [
            'distro',
            'gpu_passthrough_intel',
            'gpu_passthrough_nvidia',
            'hostname',
            'release',
            'seccomp',
            'startup',
        ]

        for option in options:
            value = create_options.get(option)

            # String, non-empty list of args or int
            if value is not None and (isinstance(value, int) or len(value)):
                print(f'Overriding {option} config value with {value}.')

                self._config.my_set(option, value)
                is_user_override = True

        if is_cli_cloud_variant:
            self._config.my_set('cloud', create_options.get('cloud'))
            is_user_override = True

        cli_systemd_nspawn_user_args = create_options.get('systemd_nspawn_user_args')

        if cli_systemd_nspawn_user_args:
            print(f'Appending additional systemd-nspawn flags from CLI to config template.')

            cli_systemd_nspawn_user_args = '\n'.join(cli_systemd_nspawn_user_args)

            systemd_nspawn_user_args = self._config.my_get('systemd_nspawn_user_args')
            systemd_nspawn_user_args = systemd_nspawn_user_args + '\n' + cli_systemd_nspawn_user_args

            self._config.my_set('systemd_nspawn_user_args', systemd_nspawn_user_args)
            is_user_override = True

        if not is_user_override:
            command = Message.get_styled(f'`{Jailmaker.SCRIPT_NAME} create`', 'magenta')
            command_help = Message.get_styled(f'`{Jailmaker.SCRIPT_NAME} create --help`', 'magenta')

            Message.dprint(
                f"""
                HINT: Run {command} without jail_name for an interactive 
                config; or use CLI args to override the default and/or template 
                options. 
                
                For more info, run: {command_help}
                """
            )

        return is_start_now


    def _ask_for_hostname(self, hostname):
        while True:
            prompt = 'Enter hostname for Jail (press ENTER or leave blank to use Jail name): '
            hostname = Message.input_with_default(prompt, hostname).strip()

            if not hostname:
                return ''

            if not self._is_valid_name_or_hostname(hostname):
                continue

            return hostname


    def _init_config_from_user_input(self, create_options, is_interactive, is_start_now):
        """
        Reads the config options from user inputs. The values read will
        replace the default options.
        """
        def _ask_and_set(key, prompt):
            answer = 'y' if self._config.my_getboolean(key) else 'n'
            self._config.my_set(key, Message.confirm(prompt, answer))


        if not is_interactive:
            return is_start_now

        print()

        # Set the hostname only if it wasn't already set via CLI or a
        # config template, falling back to the Jail name when necessary
        if not self._config.my_get('hostname'):
            self._config.my_set('hostname', self._ask_for_hostname(self._name) or self._name)

        is_cli_distro = create_options.get('distro') is not None
        is_cli_release = create_options.get('release') is not None
        is_cli_gpu_passthrough_intel = create_options.get('gpu_passthrough_intel') is not None
        is_cli_gpu_passthrough_nvidia = create_options.get('gpu_passthrough_nvidia') is not None
        is_cli_startup = create_options.get('startup') is not None
        is_config_cloud_variant = self._config.my_getboolean('cloud', False)
        config_distro = self._config.my_get('distro')
        config_release = self._config.my_get('release')

        variant = ('cloud' if is_config_cloud_variant else 'default') + ' variant'
        recommended_prompt = f'Install the recommended image ({config_distro} {config_release} - {variant})?'

        if not is_cli_distro and not is_cli_release and not Message.confirm(recommended_prompt, 'y'):
            warning = Message.get_styled('WARNING: ADVANCED USAGE', 'yellow', True)
            jlmkr = Message.get_styled(f'`{Jailmaker.SCRIPT_NAME}`', 'magenta')

            Message.dprint(
                f"""
                {warning}
    
                You may now choose a distro to install from a list of LXC images.
                Not all of them may work with {jlmkr} since these images are made for LXC.
                Distros based on systemd will probably work (e.g. Ubuntu, Arch Linux and Rocky Linux).
                """
            )

            input(Message.get_styled('Press Enter to continue...', 'green'))
            print()

            if not is_config_cloud_variant:
                print()

                question = 'Would you like to download the CLOUD variant to install the distro using cloud-init?'
                _ask_and_set('cloud', question)

                is_config_cloud_variant = self._config.my_getboolean('cloud', False)
                print()

            distros = LXC.get_images(is_cloud_variant=is_config_cloud_variant, is_return=True)

            if not distros:
                Message.fail('Failed to get the list of available images. Aborting...')

            distro = None
            release = None

            while distro not in distros:
                print()
                print('Choose from the DIST column.')
                distro = input(Message.get_styled('Distro: ', 'green'))

                if distro not in distros:
                    print()
                    Message.eprint('Please enter a valid Distro.')
                    continue

                self._config.my_set('distro', distro)

            releases = distros[distro]
            releases = ['ARCH'] if not releases else releases

            while release not in releases:
                print()
                print('Choose from the RELEASE column (or ARCH if RELEASE is empty).')
                release = input(Message.get_styled('Release: ', 'green'))

                if release not in releases:
                    print()
                    Message.eprint(f'Please enter a valid {distro} Release.')
                    continue

                self._config.my_set('release', release)

        if not is_cli_gpu_passthrough_intel and not self._config.my_getboolean('gpu_passthrough_intel'):
            _ask_and_set('gpu_passthrough_intel', 'Passthrough the Intel GPU (if present)?')

        if not is_cli_gpu_passthrough_nvidia and not self._config.my_getboolean('gpu_passthrough_nvidia'):
            _ask_and_set('gpu_passthrough_nvidia', 'Passthrough the NVIDIA GPU (if present)?')

        if not self._config.my_getboolean('seccomp'):
            question = 'Your current config will disable Secure Computing Mode (seccomp). Would you like to enable it instead?'
            self._config.my_set('seccomp', Message.confirm(question, 'n'))

        warning = Message.get_styled('WARNING: CHECK SYNTAX', 'yellow', True)

        Message.dprint(
            f"""
            {warning}
    
            You may pass additional flags to systemd-nspawn.
            With incorrect flags the Jail may not start.
            It is possible to correct/add/remove flags post-install.
            """
        )

        if Message.confirm('Show the man page for systemd-nspawn?', 'n'):
            subprocess.run(['man', 'systemd-nspawn'])
        else:
            try:
                base_os = platform.freedesktop_os_release().get('VERSION_CODENAME', config_release)
            except AttributeError:
                base_os = config_release

            Message.dprint(
                f"""
                You may read the systemd-nspawn manual online:
                https://manpages.debian.org/{base_os}/systemd-container/systemd-nspawn.1.en.html
                """
            )

        # Backslashes and colons need to be escaped in bind mount
        # options. For example, to bind mount a file called:
        #
        # weird chars :?\"
        #
        # the corresponding command would be:
        #
        # --bind-ro='/mnt/data/weird chars \:?\\"'
        bind = Message.get_styled("--bind='/mnt/pool/dataset:/home'", 'magenta')
        bind_ro = Message.get_styled("--bind-ro='/mnt/pool/dataset:/home'", 'magenta')
        macvlan = Message.get_styled("--network-macvlan=eno1 --resolv-conf=bind-host", 'magenta')

        Message.dprint(
            f"""
            Would you like to add additional systemd-nspawn flags?
              - If you have something to add, enter one or more flags separated by spaces
              - If you have nothing to add, press ENTER to continue
              - Additional flags will be appended to systemd_nspawn_user_args defined in a config template
            
            For example to mount directories inside the Jail you may:
            
            Mount the TrueNAS location /mnt/pool/dataset to the /home directory of the Jail with:
            {bind}
            
            Or the same, but readonly, with:
            {bind_ro}
            
            Or create Macvlan interface with:
            {macvlan}
            """
        )

        additional_flags = Message.get_styled('Additional Flags: ', 'green')
        additional_user_args = shlex.split(input(additional_flags) or '')

        if additional_user_args:
            print(f'Appending additional systemd-nspawn flags from user input to config template.')

            additional_user_args = '\n'.join(additional_user_args)

            systemd_nspawn_user_args = self._config.my_get('systemd_nspawn_user_args')
            systemd_nspawn_user_args = systemd_nspawn_user_args + '\n' + additional_user_args

            self._config.my_set('systemd_nspawn_user_args', systemd_nspawn_user_args)

        command = Message.get_styled(f'`{Jailmaker.SCRIPT_NAME} startup`', 'magenta')

        Message.dprint(
            f"""
            The {command} command can automatically start a 
            selection of Jails. This comes in handy when you want to 
            automatically start multiple Jails after booting TrueNAS CE 
            (e.g. from a Post Init Script).
            """
        )

        if not is_cli_startup and not self._config.my_getboolean('startup'):
            question = f'Do you want to start this Jail with the following startup command?: {Jailmaker.SCRIPT_NAME} startup?'
            self._config.my_set('startup', Message.confirm(question, 'n'))
            print()

        if not is_start_now:
            question = 'Do you want to start this Jail IMMEDIATELY after creating the Jail?'
            is_start_now = Message.confirm(question, 'y')
            print()

        return is_start_now


    def _init_create_data(self, create_options):
        """
        Returns the data needed to create the Jail. The data will be
        processed and initialized in the order that follows, with the
        latter options replacing the previous options, essentially
        giving the latter higher precedence. Options will be read from
        the following:

        1. Default config (DEFAULT_CONFIG)
        2. Config template (-c or --config or interactive or STDIN)
        3. CLI flags (--seccomp, --startup, etc.)
        4. Interactive inputs (when jail_name is omitted)
        """
        def _ask_jail_name(name):
            while True:
                print()
                name = Message.input_with_default('Enter Jail name: ', name).strip()

                if not (self._is_valid_name_or_hostname(name)  and self._is_name_available(name)):
                    continue

                return name


        self._init_config()

        config_path = create_options.get('config')

        is_interactive = not self._name
        self._name = _ask_jail_name(self._name) if is_interactive else self._name

        if not (isinstance(self._name, str)
            and self._is_valid_name_or_hostname(self._name)
            and self._is_name_available(self._name)
        ):
            return None, None

        self._init_config_from_template(config_path, is_interactive)
        is_start_now = self._init_config_from_cli(create_options)
        is_start_now = self._init_config_from_user_input(
            create_options,
            is_interactive,
            is_start_now
        )

        return is_start_now


    def _cleanup(self, dataset=None):
        """
        Clean up Jail.
        """
        dataset = dataset or System.get_zfs_dataset(self._system_path)

        if dataset:
            Message.eprint(f'Cleaning up "{self._system_path}"...')

            if not System.remove_zfs_dataset(self._system_path):
                print()
                Message.eprint(f'Failed to delete "{self._system_path}"; pool/dataset is busy or resource is in use.')

            print()
            return

        # Workaround for shutil.rmtree() FileNotFoundError race
        # condition, which should be fixed in Python 3.13
        #
        # <https://github.com/python/cpython/issues/73885>
        # <https://stackoverflow.com/a/70549000>
        if self._system_path.is_dir():
            def _onerror(func, path, exc_info):
                exc_type, exc_value, exc_traceback = exc_info

                if not issubclass(exc_type, FileNotFoundError):
                    raise exc_value

                if issubclass(exc_type, PermissionError):
                    # Update the file permissions with the immutable and
                    # append-only bit cleared
                    subprocess.run(['chattr', '-i', '-a', path], stderr=subprocess.DEVNULL)

                    # Reattempt the removal
                    func(path)

            Message.eprint(f'Cleaning up: {self._system_path}.')
            shutil.rmtree(self._system_path, onerror=_onerror)
            print()


    def _set_hostname(self, hostname, is_cloud_variant):
        """
        Updates the internal hostname with a custom value, then prepend
        the internal hostname to the top of the hosts file to preserve
        the hostname named after the Jail.
        """
        if not hostname:
            # Nothing to do
            return

        # Configure the hostname using cloud-init?
        if is_cloud_variant:
            meta_data_file = self._rootfs_path / 'var/lib/cloud/seed/nocloud/meta-data'
            meta_data_file.parent.mkdir(parents=True, exist_ok=True)

            meta_data = cleandoc(
                f"""
                instance-id: {self._name}
                local-hostname: {hostname}
                """
            )

            print(meta_data, file=meta_data_file.open('w'))
            return

        if hostname == self._name:
            # Nothing to do
            return

        hostname_file = self._rootfs_path / 'etc/hostname'
        current_hostname = hostname_file.read_text().strip()

        if hostname == current_hostname:
            # Nothing to do
            return

        print(hostname, file=hostname_file.open('w'))

        hosts_file = self._rootfs_path / 'etc/hosts'

        if not hosts_file.exists():
            return

        hosts = hosts_file.read_text()
        new_entry = f'127.0.1.1\t{hostname} '

        # When creating a new Jail, there won't be space after the
        # hostname; the space gets added to the end just in case someone
        # were to rename the hostname to something else contain a
        # substring of the original (i.e. "my-jail-test" to "my-jail")
        if self._name in hosts:
            hosts = hosts.replace(self._name, f'{hostname} ')
        elif current_hostname in hosts:
            old_entry = f'127.0.1.1\t{current_hostname} '
            hosts = hosts.replace(old_entry, new_entry)
        else:
            hosts = f'{new_entry}\n{hosts}'

        print(hosts.strip(), file=hosts_file.open('w'))


    def _is_jail_exists(self):
        if self._is_name_available(self._name, False):
            Message.eprint(f'Jail with name "{self._name}" does not exist.')
            return False

        return True


    def create(self, **create_options):
        """
        Creates a new Jail.
        """
        print(Message.DISCLAIMER)

        if Jailmaker.SCRIPT_DIR_PATH.name != 'jailmaker':
            dataset_name = Message.get_styled('`jailmaker`', 'magenta')
            script_name = Message.get_styled(f'`{Jailmaker.SCRIPT_NAME}`', 'magenta')

            Message.dprint(
                f"""
                {Jailmaker.SCRIPT_NAME} needs to create files.
                Currently it cannot decide if it is safe to create files in:
                
                {Jailmaker.SCRIPT_DIR_PATH}
                
                Please create a dedicated dataset called {dataset_name}, store {script_name} there and try again.
                """,
                True
            )

            return 1

        if not System.get_mount_point(Jailmaker.SCRIPT_DIR_PATH).is_relative_to('/mnt'):
            warning = Message.get_styled('WARNING: BEWARE OF DATA LOSS', 'yellow', True)
            script_name = Message.get_styled(f'`{Jailmaker.SCRIPT_NAME}`', 'magenta')
            script_path = Message.get_styled(f'`{Jailmaker.SCRIPT_DIR_PATH}`', 'magenta')
            mnt = Message.get_styled('`/mnt`', 'magenta')

            Message.dprint(
                f"""
                {warning}
    
                {script_name} should be on a dataset mounted under {mnt}, but currently is not.
                Storing it on the boot-pool means losing all Jails when updating TrueNAS.
                
                Jails will be stored under: {script_path}
                """
            )

        self._name = create_options.get('jail_name')
        is_start_now = self._init_create_data(create_options)

        if self._name is None:
            return 1

        self._set_system_path()
        hostname = self._config.my_get('hostname')
        is_cloud_variant = self._config.my_getboolean('cloud', False)
        distro = self._config.my_get('distro')
        release = self._config.my_get('release')

        # Clean up in except, but only when the self._system_path is
        # finalized; otherwise the wrong directory may be affected
        try:
            # Create the dir or dataset where to store the Jails
            if not Jailmaker.JAILS_DIR_PATH.exists():
                if System.get_zfs_dataset(Jailmaker.SCRIPT_DIR_PATH):
                    # Creating "jails" dataset if "jailmaker" is a ZFS
                    # dataset
                    System.create_zfs_dataset(Jailmaker.JAILS_DIR_PATH)
                else:
                    Jailmaker.JAILS_DIR_PATH.mkdir(parents=True, exist_ok=True)

                Jailmaker.JAILS_DIR_PATH.chmod(0o755)

            # Creating a dataset for the Jail if the Jails dir is a
            # dataset
            if System.get_zfs_dataset(Jailmaker.JAILS_DIR_PATH):
                System.create_zfs_dataset(self._system_path)

            jail_config_path = System.get_jail_config_path(self._name)
            self._set_rootfs_path()

            # Create directory for rootfs
            self._rootfs_path.mkdir(parents=True, exist_ok=True)

            # LXC download script needs to write to this file during
            # installation; however, it will be removed later because it
            # isn't needed
            jail_config_path.open('a').close()

            return_code = LXC.get_images(
                self._name,
                self._system_path,
                self._rootfs_path,
                distro,
                release,
                is_cloud_variant
            )

            if return_code != 0:
                self._cleanup()
                return return_code

            # Assuming the name of the Jail is "myjail" and the command
            # "machinectl shell myjail" fails, try the following:
            #
            # Stop the Jail with:
            # $ machinectl stop myjail
            #
            # And start a shell inside the Jail without the --boot
            # option:
            # $ systemd-nspawn -q -D jails/myjail/rootfs /bin/sh
            #
            # Then set a root password with:
            # $ passwd
            # $ exit
            #
            # In case of amazonlinux the following may need to be run
            # first:
            # $ yum update -y && yum install -y passwd
            #
            # Then log in from the host via:
            # $ machinectl login myjail
            #
            # SSH should also be enabled inside the Jail to login, but
            # if
            # that doesn't work (e.g. for alpine) get a shell via:
            # $ nsenter -t $(machinectl show myjail -p Leader --value) -a /bin/sh -l
            #
            # But alpine Jails made with Jailmaker have other issues,
            # such as not shutting down cleanly via systemctl and
            # machinectl.

            # Use chroot to correctly resolve absolute /sbin/init
            # symlink
            with Chroot(self._rootfs_path):
                system_name = Path('/sbin/init').resolve().name

            os_id = System.get_jail_os_info(self._name).get('ID')

            if system_name != 'systemd' and os_id and os_id != 'nixos':
                warning = Message.get_styled('WARNING: DISTRO NOT SUPPORTED', 'yellow', True)
                systemd = Message.get_styled('systemd', 'magenta', True)
                machinectl_command = Message.get_styled(
                    f'`machinectl shell {self._name}`',
                    'magenta'
                )
                nsenter_command = Message.get_styled(
                    f'`nsenter -t $(machinectl show {self._name} -p Leader --value) -a /bin/sh -l`',
                    'magenta'
                )
                usage = Message.get_styled(
                    f'Using this distro with {Jailmaker.SCRIPT_NAME} is NOT recommended.',
                    'yellow',
                    True
                )

                Message.dprint(
                    f"""
                    {warning}
    
                    Chosen distro doesn't appear to use {systemd}...
    
                    You probably will not get a shell with: {machinectl_command}
    
                    You may get a shell with this command: {nsenter_command}
    
                    Read about the downsides of nsenter:
                    https://github.com/systemd/systemd/issues/12785#issuecomment-503019081
    
                    {usage}
                    """
                )

                print('Autostart has been disabled.')
                print('You need to start this Jail manually.')
                self._config.my_set('startup', 0)
                is_start_now = False

            # Remove config files created by systemd
            (self._rootfs_path / 'etc/machine-id').unlink(missing_ok=True)
            (self._rootfs_path / 'etc/resolv.conf').unlink(missing_ok=True)

            # Enable cloud-init
            if is_cloud_variant:
                (self._rootfs_path / 'etc/cloud/cloud-init.disabled').unlink(missing_ok=True)

                cloud_init = self._config.my_get('cloud_init') or None

                if isinstance(cloud_init, str):
                    if not cloud_init.startswith('#cloud-config'):
                        cloud_init = f'#cloud-config\n\n{cloud_init}'

                    user_data_file = self._rootfs_path / 'var/lib/cloud/seed/nocloud/user-data'
                    user_data_file.parent.mkdir(parents=True, exist_ok=True)
                    print(f'Creating user-data file for cloud-init: {user_data_file}.')
                    print(cloud_init, file=user_data_file.open('w'))

                    manage_hosts_file = self._rootfs_path / 'etc/cloud/cloud.cfg.d/01_manage_hosts.cfg'
                    print(f'Creating cloud-init config file for manage_etc_hosts: {manage_hosts_file}.')
                    print('manage_etc_hosts: true', file=manage_hosts_file.open('w'))

            # Prevent root login failures when logging in with Secure
            # TTY
            #
            # <https://github.com/systemd/systemd/issues/852>
            terminal_devices = '\n'.join([f'pts/{i}' for i in range(0, 11)])
            print(terminal_devices, file=(self._rootfs_path / 'etc/securetty').open('w'))

            # Modify default network settings with a bridged network
            # setup, but only when not using cloud-init and when
            # network_dir_path exists.
            network_dir_path = self._rootfs_path / 'etc/systemd/network'

            if not is_cloud_variant and network_dir_path.is_dir():
                user_args = self._config.my_get('systemd_nspawn_user_args', '')
                host0_network_file = self._rootfs_path / 'lib/systemd/network/80-container-host0.network'

                # Check if default host0 network file exists
                if '--network-bridge' in user_args and host0_network_file.is_file():
                    # Override the default 80-container-host0.network
                    # file (by using the same name). This config applies
                    # when using the --network-bridge option of
                    # systemd-nspawn Disable LinkLocalAddressing on
                    # IPv4, or else the container won't get IP address
                    # via DHCP, but keep it enabled on IPv6, as SLAAC
                    # and DHCPv6 both require a local-link address to
                    # function
                    host0 = host0_network_file.read_text()
                    host0 = host0.replace('LinkLocalAddressing=yes', 'LinkLocalAddressing=ipv6')

                    print(host0, file=(network_dir_path / '80-container-host0.network').open('w'))

                # Setup DHCP for MACVLAN network interfaces. This config
                # applies when using the --network-macvlan option of
                # systemd-nspawn.
                #
                # <https://www.debian.org/doc/manuals/debian-reference/ch05.en.html#_the_modern_network_configuration_without_gui>
                if '--network-macvlan' in user_args:
                    macvlan_settings = cleandoc(
                        """
                        [Match]
                        Virtualization=container
                        Name=mv-*
        
                        [Network]
                        DHCP=yes
                        LinkLocalAddressing=ipv6
        
                        [DHCPv4]
                        UseDNS=true
                        UseTimezone=true
                        """
                    )

                    print(macvlan_settings, file=(network_dir_path / 'mv-dhcp.network').open('w'))

                # Setup DHCP for veth-extra network interfaces. This
                # config applies when using the --network-veth-extra
                # option of systemd-nspawn.
                #
                # <https://www.debian.org/doc/manuals/debian-reference/ch05.en.html#_the_modern_network_configuration_without_gui>
                if '--network-veth-extra' in user_args:
                    veth_extra_settings = cleandoc(
                        """
                        [Match]
                        Virtualization=container
                        Name=vee-*
        
                        [Network]
                        DHCP=yes
                        LinkLocalAddressing=ipv6
        
                        [DHCPv4]
                        UseDNS=true
                        UseTimezone=true
                        """
                    )

                    print(veth_extra_settings, file=(network_dir_path / 'vee-dhcp.network').open('w'))

                # Override preset which caused systemd-networkd to be
                # disabled (e.g. Fedora 39)
                #
                # <https://www.freedesktop.org/software/systemd/man/latest/systemd.preset.html>
                # <https://github.com/lxc/lxc-ci/blob/f632823ecd9b258ed42df40449ec54ed7ef8e77d/images/fedora.yaml#L312C5-L312C38>
                preset_path = self._rootfs_path / 'etc/systemd/system-preset'
                preset_path.mkdir(parents=True, exist_ok=True)

                preset_file = preset_path / '00-jailmaker.preset'
                print('enable systemd-networkd.service', file=preset_file.open('w'))

            self._set_hostname(hostname, is_cloud_variant)

            with jail_config_path.open('w') as fp:
                self._config.my_write(fp)

            jail_config_path.chmod(0o600)
        except BaseException as error:
            # Clean up on any exceptions and rethrow
            self._cleanup()
            raise error

        return self.start() if is_start_now else 0


    def show_status(self, args):
        """
        Shows the status of the systemd service wrapping the Jail with
        the given name.
        """
        if not (self._is_valid_name_or_hostname(self._name) and self._is_jail_exists()):
            return 1

        try:
            machinectl = subprocess.run(['machinectl', 'status', self._name, *args], check=True)
        except subprocess.CalledProcessError as e:
            return e.returncode

        return machinectl.returncode


    def show_log(self, args):
        """
        Shows the log file of the Jail with given name.
        """
        if not (self._is_valid_name_or_hostname(self._name) and self._is_jail_exists()):
            return 1

        try:
            journalctl = ['journalctl', '-u', f'{Jailmaker.SHORTNAME}-{self._name}', *args]
            journalctl = subprocess.run(journalctl, check=True)
        except subprocess.CalledProcessError as e:
            return e.returncode

        return journalctl.returncode


    def edit(self):
        """
        Edit Jail with given name.
        """
        if not (self._is_valid_name_or_hostname(self._name) and self._is_jail_exists()):
            return 1

        jail_config_file = System.get_jail_config_path(self._name)
        old_config = jail_config_file.read_text()

        try:
            subprocess.run([System.get_text_editor(), jail_config_file], check=True)
        except subprocess.CalledProcessError as e:
            Message.eprint(f'An error occurred while editing {jail_config_file}.')
            return e.returncode

        new_config = jail_config_file.read_text()

        if not (self._is_running() and new_config != old_config):
            return 0

        print()
        question = dedent(
            f"""
            You must restart "{self._name}" for your changes to take effect. 
            
            Would you like to restart the Jail now?
            """.rstrip()
        )
        question = Message.get_styled(question, 'yellow')

        if Message.confirm(question, 'n'):
            print()
            return self.restart()

        print()
        return 0


    def remove(self):
        """
        Remove Jail with given name.
        """
        if not (self._is_valid_name_or_hostname(self._name) and self._is_jail_exists()):
            return 1

        self._set_system_path()
        dataset = System.get_zfs_dataset(self._system_path)

        if dataset:
            Message.dprint(
                f"""
                DANGER: THE "{dataset}" DATASET IS 
                GOING TO BE DELETED ALONG WITH ALL ZFS SNAPSHOTS. BACK UP 
                YOUR DATA BEFORE CONTINUING; PRESS CTRL+C TO ABORT!
                """,
                color='red'
            )

        check = input(Message.get_styled(
            f'\nFINAL WARNING: Type "{self._name}" to confirm Jail deletion.\n\n',
            'yellow'
        ))

        if check != self._name:
            Message.eprint('Wrong name entered. Jail was not deleted.')
            print()
            return 1

        print()
        self._set_system_path()
        return_code = self.stop()

        if return_code != 0:
            return return_code

        print()
        self._cleanup(dataset)
        return 0


    def rename(self, new_name):
        """
        Renames a Jail with given name to the target name, along with
        the dataset/directory on the Host.
        """
        def _start():
            # Update the paths using the new Jail name
            self._name = new_name
            self._set_system_path()
            self._set_rootfs_path()

            print()

            jlmkr_edit = Message.get_styled(f'`jlmkr.py edit {self._name}`', 'magenta')

            Message.dprint(
                f"""
                Jail was renamed successfully; however, the hostname was not. You may update the 
                hostname now or you can do so later using {jlmkr_edit}.
                """,
                False,
                'yellow'
            )
            print()

            if Message.confirm('Would you like to update the hostname in the Jail now?', 'y'):
                self._init_config()

                config_path = System.get_jail_config_path(self._name)

                if not self._config.parse_config_file(config_path):
                    Message.eprint('Configuration file is missing. Aborting...')
                    return 1

                new_hostname = self._ask_for_hostname(self._name) or self._name

                is_cloud_variant = self._config.my_getboolean('cloud', False)
                self._set_hostname(new_hostname, is_cloud_variant)
                self._config.my_set('hostname', new_hostname)

                with config_path.open('w') as fp:
                    self._config.my_write(fp)

                config_path.chmod(0o600)
                print()

            print(f'Starting Jail with new name "{self._name}"...')
            self.start()
            print()

            jlmkr_exec = Message.get_styled(f'`jlmkr.py exec {self._name} ifconfig`', 'magenta')

            Message.dprint(
                f"""
                Just as a reminder, be sure to update the MAC Address on your router if you have a 
                Static IP Reservation configured for this Jail. You can obtain the new MAC Address  
                using the following command or using whatever network package you have installed in 
                the Jail:
                {jlmkr_exec}
                """,
                False,
                'yellow'
            )
            print()

            return 0


        if not (self._is_name_available(new_name)
            and self._is_valid_name_or_hostname(self._name)
            and self._is_jail_exists()
        ):
            return 1

        self._set_system_path()
        old_path = System.get_zfs_dataset(self._system_path)
        is_dataset = bool(old_path)

        new_path = old_path.replace(f'/{self._name}', f'/{new_name}')

        if not is_dataset:
            old_path = Path(self._system_path)
            new_path = old_path.with_name(new_name)

        dataset_or_directory = 'DATASET' if is_dataset else 'DIRECTORY'

        Message.dprint(
            f"""
            DANGER: THE JAIL AND THE "{old_path}" {dataset_or_directory}  
            ARE GOING TO BE RENAMED, WHICH WILL CHANGE THE MAC ADDRESS OF ONE OR 
            MORE NETWORK INTERFACES. IF YOU HAVE A STATIC IP RESERVATION SET ON 
            YOUR ROUTER FOR THE JAIL, BE SURE TO UPDATE THE MAC ADDRESS 
            ACCORDINGLY. BACK UP YOUR DATA BEFORE CONTINUING; PRESS CTRL+C TO ABORT!
            """,
            color='red'
        )

        check = input(Message.get_styled(
            f'\nWARNING: Type "{new_name}" to confirm renaming the Jail.\n\n',
            'yellow'
        ))

        if check != new_name:
            Message.eprint('Wrong name entered. Aborting....')
            print()
            return 1

        if self._is_running():
            print()

            question = f"""
                Jail "{self._name}" is currently running and will need to be  
                stopped and restarted. Would you like to continue?
            """
            question = ' '.join(question.split())

            if not Message.confirm(question, 'n'):
                print('You decided to stop... Aborting....')
                print()
                return 0

            return_code = self.stop()

            if return_code != 0:
                return return_code

        if is_dataset:
            if not System.rename_zfs_dataset(old_path, new_path):
                print()
                Message.eprint(f'Failed to rename "{self._name}"; pool/dataset is busy or resource is in use.')

            return _start()

        # Rename a legacy Jail that was never converted to a dataset
        old_path.rename(new_path)

        if not new_path.exists():
            print()
            Message.eprint(f'Failed to rename "{self._name}"; an unknown error occurred.')

        return _start()




    def start(self):
        """
        Starts Jail with given name.
        """
        if not (self._is_valid_name_or_hostname(self._name) and self._is_jail_exists()):
            return 1

        if self._is_running():
            Message.eprint(f'Skipped starting Jail {self._name}. It appears to be running already...')
            return 0

        self._set_system_path()
        self._set_rootfs_path()
        self._init_config()

        if not self._config.parse_config_file(System.get_jail_config_path(self._name)):
            Message.eprint('Configuration file is missing. Aborting...')
            return 1

        is_cloud_variant = self._config.my_getboolean('cloud')
        hostname = self._config.my_get('hostname')
        is_seccomp = self._config.my_getboolean('seccomp')
        initial_setup_timeout = self._config.my_get('initial_setup_timeout')

        systemd_run_extra_args = [
            f'--unit={Jailmaker.SHORTNAME}-{self._name}',
            f'--working-directory={self._system_path}',
            f'--description=My nspawn Jail {self._name} [created with Jailmaker]',
        ]

        systemd_nspawn_extra_args = [
            f'--machine={self._name}',
            f'--directory={self.JAIL_ROOTFS_NAME}',
        ]

        # The systemd-nspawn manual explicitly mentions:
        # * Device nodes may not be created
        # <https://www.freedesktop.org/software/systemd/man/systemd-nspawn.html>
        #
        # * This means Docker images containing device nodes can't be
        # pulled
        # <https://github.com/moby/moby/issues/35245>
        #
        # * The solution is to use DevicePolicy=auto
        # <https://github.com/kinvolk/kube-spawn/pull/328>
        #
        # * DevicePolicy=auto is the default for systemd-run and allows
        # access to all devices as long as the --property=DeviceAllow=
        # flag isn't added
        # <https://manpages.debian.org/bookworm/systemd/systemd.resource-control.5.en.html>
        #
        # We can now successfully run:
        # $ mknod /dev/port c 1 4
        #
        # Or pull Docker images containing device nodes:
        # $ docker pull oraclelinux@sha256:d49469769e4701925d5145c2676d5a10c38c213802cf13270ec3a12c9c84d643

        self._set_hostname(hostname, is_cloud_variant)
        self._passthrough_intel(systemd_nspawn_extra_args)
        self._passthrough_nvidia(systemd_nspawn_extra_args)

        if is_seccomp is False:
            # Disabling seccomp filtering by passing
            # --setenv=SYSTEMD_SECCOMP=0 to systemd-run will improve
            # performance at the expense of security; it allows syscalls
            # which otherwise would be blocked or would have to be
            # explicitly allowed by passing --system-call-filter to
            # systemd-nspawn
            # <https://github.com/systemd/systemd/issues/18370>
            #
            # However, an additional layer of seccomp filtering may be
            # undesirable. For example when using Docker to run
            # containers inside the Jail created with systemd-nspawn.
            # Even though seccomp filtering is disabled for the
            # systemd-nspawn Jail itself, Docker can still use seccomp
            # filtering to restrict the actions available within its
            # containers.
            #
            # Proof that seccomp can be used inside a Jail started with
            # --setenv=SYSTEMD_SECCOMP=0
            #
            # Run a command in a Docker container which is blocked by
            # the default Docker seccomp profile:
            #
            # $ docker run --rm -it debian:jessie unshare --map-root-user --user sh -c whoami
            # unshare: unshare failed: Operation not permitted
            #
            # Now run unconfined to show command runs successfully:
            #
            # $ docker run --rm -it --security-opt seccomp=unconfined debian:jessie unshare --map-root-user --user sh -c whoami
            # root
            systemd_run_extra_args += ['--setenv=SYSTEMD_SECCOMP=0']

        pre_start_hook = self._config.my_get('pre_start_hook')
        post_start_hook = self._config.my_get('post_start_hook')
        post_stop_hook = self._config.my_get('post_stop_hook')

        # Add hooks to execute commands on the host before/after
        # starting and after stopping a Jail
        self._add_hook(systemd_run_extra_args, pre_start_hook, 'ExecStartPre')
        self._add_hook(systemd_run_extra_args, post_start_hook, 'ExecStartPost')
        self._add_hook(systemd_run_extra_args, post_stop_hook, 'ExecStopPost')

        is_cloud_init = False
        initial_setup = ''

        # Only initialize "initial_setup" when creating a new Jail (from
        # a config template), which is determined by the existence of
        # the Machine ID
        if not (self._rootfs_path / 'etc/machine-id').exists():
            is_cloud_init = bool(self._config.my_get('cloud_init', False))
            initial_setup = self._config.my_get('initial_setup', '')

        if is_cloud_init or initial_setup:
            # Wait for the Jail's init system to be ready before
            # executing everything in "initial_setup" or when cloud-init
            # has finished initializing the Jail
            systemd_nspawn_extra_args += ['--notify-ready=yes']

            # Set the custom timeout for the initial setup when needed
            if initial_setup_timeout:
                systemd_run_extra_args += [f'--property=TimeoutStartSec={initial_setup_timeout}']

        start_command = [
            'systemd-run',
            *shlex.split(self._config.my_get('systemd_run_default_args')),
            *systemd_run_extra_args,
            '--',
            'systemd-nspawn',
            *shlex.split(self._config.my_get('systemd_nspawn_default_args')),
            *systemd_nspawn_extra_args,
            *shlex.split(self._config.my_get('systemd_nspawn_user_args')),
        ]

        Message.dprint(
            f"""
            Starting Jail {self._name} with the following command:
    
            {shlex.join(start_command)}
            """
        )

        if is_cloud_init or initial_setup:
            print(Message.get_styled('Performing initial setup. Please wait...', 'green'))

            if '--network-bridge' in self._config.my_get('systemd_nspawn_user_args', ''):
                print(Message.get_styled(
                    'Waiting for networking in the Jail to be ready...',
                    'yellow'
                ))
                print(Message.get_styled(
                    'This may take up to 90 seconds when bridged networking with STP is enabled.',
                    'yellow'
                ))

            print()

        # Executes the systemd subprocess in a thread, just in case
        # cloud-init is used so that the output from cloud-init could
        # appear on STDOUT. If cloud-init isn't used, the thread for
        # _tail_cloud_init_log() will be deferred.
        self._init_kill_event()
        log_thread = Thread(target=self._tail_cloud_init_log, args=(is_cloud_init,))
        start_thread = Thread(target=self._start_jail, args=(start_command,))

        log_thread.start()
        start_thread.start()
        start_thread.join()
        self._kill()

        if self._return_code != 0:
            return self._return_code

        print()
        self._run_initial_setup(initial_setup)

        return self._return_code


    def stop(self):
        """
        Stop Jail with given name and wait until stopped.
        """
        if not (self._is_valid_name_or_hostname(self._name) and self._is_jail_exists()):
            return 1

        if not self._is_running():
            return 0

        try:
            machinectl = subprocess.run(['machinectl', 'poweroff', self._name], check=True)
        except subprocess.CalledProcessError as e:
            Message.eprint('Error while stopping Jail.')
            return e.returncode

        print(f'Wait for {self._name} to stop', end='', flush=True)

        while self._is_running():
            time.sleep(1)
            print('.', end='', flush=True)

        print()
        print()

        return machinectl.returncode


    def restart(self):
        """
        Restart Jail with given name.
        """
        return_code = self.stop()

        if return_code != 0:
            Message.eprint('Abort restart.')
            return return_code

        return self.start()


    def shell(self, args):
        """
        Opens a shell in the Jail with given name.
        """
        if not (self._is_valid_name_or_hostname(self._name) and self._is_jail_exists()):
            return 1

        if args:
            print()
            Message.eprint('The `shell` command no longer accepts arguments. Use `exec` instead.')
            print()
            return 1

        try:
            machinectl = subprocess.run(['machinectl', 'shell', self._name], check=True)
        except subprocess.CalledProcessError as e:
            return e.returncode

        return machinectl.returncode


    def exec(self, cmd_and_args):
        """
        Executes a command in the Jail with given name and returns the
        return code
        """
        if not (self._is_valid_name_or_hostname(self._name) and self._is_jail_exists()):
            return 1

        try:
            systemd_run = self._exec_command(cmd_and_args)
        except subprocess.CalledProcessError as e:
            return e.returncode

        return systemd_run.returncode


class Jailmaker:
    SCRIPT_PATH = Path(__file__).resolve()
    SCRIPT_NAME = SCRIPT_PATH.name
    SCRIPT_DIR_PATH = SCRIPT_PATH.parent
    JAILS_DIR_PATH = SCRIPT_DIR_PATH / 'jails'
    SHORTNAME = 'jlmkr'

    _JAIL_NAME_HELP = {
        'name_or_flags': 'jail_name',
        'help': 'Name of the Jail'
    }

    @property
    def _COMMANDS(self):
        return [
            {
                'name': 'create',
                'help': 'Create a new Jail',
                'func': Jail().create,
                'split_args': True,
                'options_or_positional_args': [
                    self._JAIL_NAME_HELP | {'nargs': '?'},
                    {
                        'name_or_flags': '--timeout',
                        'help': 'Timeout in seconds for the initial setup; defaults to 90 seconds if omitted',
                        'type': int,
                    },
                    {
                        'name_or_flags': '--cloud',
                        'help': 'Install cloud variant of the Linux distribution; allows the Jail to be provisioned using cloud-init; requires --distro and --release',
                        'type': int,
                        'choices': [0, 1],
                    },
                    {
                        'name_or_flags': '--distro',
                        'help': 'Linux distribution to install; requires --release',
                    },
                    {
                        'name_or_flags': '--release',
                        'help': 'Codename or version of the Linux distribution to install; requires --distro',
                    },
                    {
                        'name_or_flags': '--hostname',
                        'help': "Custom internal Hostname inside the Jail; omitting will default to using the Jail's name",
                    },
                    {
                        'name_or_flags': '--seccomp',
                        'help': 'Toggle Secure Computing Mode (seccomp); disabling seccomp filtering improves performance at the expense of security',
                        'type': int,
                        'choices': [0, 1],
                    },
                    {
                        'name_or_flags': '--startup',
                        'help': f'Start this Jail when running: {Jailmaker.SCRIPT_NAME} startup',
                        'type': int,
                        'choices': [0, 1],
                    },
                    {
                        'name_or_flags': '--start',
                        'help': 'Start Jail after create',
                        'action': 'store_true',
                    },
                    {
                        'name_or_flags': ['-c', '--config'],
                        'help': 'Path to config file template or - for stdin',
                    },
                    {
                        'name_or_flags': ['-gi', '--gpu_passthrough_intel'],
                        'help': 'Enable or disable Intel GPU Passthrough',
                        'type': int,
                        'choices': [0, 1],
                    },
                    {
                        'name_or_flags': ['-gn', '--gpu_passthrough_nvidia'],
                        'help': 'Enable or disable NVIDIA GPU Passthrough',
                        'type': int,
                        'choices': [0, 1],
                    },
                    {
                        'name_or_flags': 'systemd_nspawn_user_args',
                        'help': 'Additional systemd-nspawn flags (Will be merged with systemd_nspawn_user_args in config template)',
                        'nargs': '*',
                    },
                ],
            },
            {
                'name': 'edit',
                'help': f'Edit Jail config with "{System.get_text_editor()}" text editor',
                'func': lambda jail_name: Jail(jail_name).edit(),
                'options_or_positional_args': [self._JAIL_NAME_HELP.copy()],
            },
            {
                'name': 'exec',
                'help': 'Execute a command in the Jail',
                'func': lambda jail_name, cmd: Jail(jail_name).exec(cmd),
                'split_args': True,
                'options_or_positional_args': [
                    self._JAIL_NAME_HELP.copy(),
                    {
                        'name_or_flags': 'cmd',
                        'help': 'Command with or without arguments to execute',
                        'nargs': '+',
                    },
                ],
            },
            {
                'name': 'help',
                'help': 'Show this help message and exit',
                'func': self.show_help,
                'options_or_positional_args': [
                    {
                        'name_or_flags': ['-v', '--verbose'],
                        'help': 'Show the verbose help message and exit',
                        'action': 'store_true',
                    },
                ]
            },
            {
                'name': 'images',
                'help': 'List available images to create Jails from',
                'func': lambda cloud: LXC.get_images(is_cloud_variant=cloud),
                'options_or_positional_args': [
                    {
                        'name_or_flags': '--cloud',
                        'help': 'Display the the Linux distributions that support cloud-init',
                        'action': 'store_true',
                    },
                ]
            },
            {
                'name': 'list',
                'help': 'List Jails',
                'func': self.show_jails,
            },
            {
                'name': 'log',
                'help': 'Show Jail log',
                'func': lambda jail_name, args: Jail(jail_name).show_log(args),
                'split_args': True,
                'options_or_positional_args': [
                    self._JAIL_NAME_HELP.copy(),
                    {
                        'name_or_flags': 'args',
                        'help': 'Args to pass to journalctl',
                        'nargs': '*',
                    },
                ],
            },
            {
                'name': 'nvidia',
                'help': 'Install or uninstall NVIDIA Proprietary driver on host (TrueNAS Goldeye or newer only)',
                'func': GPU.nvidia_proprietary_driver,
                'options_or_positional_args': [
                    {
                        'name_or_flags': '--action',
                        'help': 'NVIDIA Proprietary driver actions',
                        'choices': ['install', 'uninstall', 'status', 'version'],
                        'required': True,
                    },
                ],
            },
            {
                'name': 'remove',
                'help': 'Remove a Jail',
                'func': lambda jail_name: Jail(jail_name).remove(),
                'options_or_positional_args': [self._JAIL_NAME_HELP.copy()],
            },
            {
                'name': 'rename',
                'help': 'Rename a Jail',
                'func': lambda jail_name, new_name: Jail(jail_name).rename(new_name),
                'split_args': True,
                'options_or_positional_args': [
                    self._JAIL_NAME_HELP.copy(),
                    {
                        'name_or_flags': 'new_name',
                        'help': 'New name for the Jail',
                        'type': str,
                    },
                ],
            },
            {
                'name': 'restart',
                'help': 'Restart a running Jail',
                'func': lambda jail_name: Jail(jail_name).restart(),
                'options_or_positional_args': [self._JAIL_NAME_HELP.copy()],
            },
            {
                'name': 'shell',
                'help': 'Open a shell in running Jail (alias for machinectl shell)',
                'func': lambda jail_name, args: Jail(jail_name).shell(args),
                'split_args': True,
                'options_or_positional_args': [
                    self._JAIL_NAME_HELP.copy(),
                    {
                        'name_or_flags': 'args',

                        # Args are only being accepted in order to
                        # display the message to use "exec" instead
                        'nargs': '*',
                    },
                ],
            },
            {
                'name': 'start',
                'help': 'Start a Jail',
                'func': lambda jail_name: Jail(jail_name).start(),
                'options_or_positional_args': [self._JAIL_NAME_HELP.copy()],
            },
            {
                'name': 'startup',
                'help': 'Start selected Jails',
                'func': self.startup,
            },
            {
                'name': 'status',
                'help': 'Show Jail status',
                'func': lambda jail_name, args: Jail(jail_name).show_status(args),
                'split_args': True,
                'options_or_positional_args': [
                    self._JAIL_NAME_HELP.copy(),
                    {
                        'name_or_flags': 'args',
                        'help': 'Args to pass to systemctl',
                        'nargs': '*',
                    },
                ],
            },
            {
                'name': 'stop',
                'help': 'Stop a running Jail',
                'func': lambda jail_name: Jail(jail_name).stop(),
                'options_or_positional_args': [self._JAIL_NAME_HELP.copy()],
            },
        ]

    def __init__(self):
        self._parser = argparse.ArgumentParser(
            description=__doc__,
            epilog=Message.DISCLAIMER,
            allow_abbrev=False
        )

        self._parser.add_argument('-v', '--version', action='version', version=__version__)

        subparser = self._parser.add_subparsers(
            title='commands',
            dest='command',
            metavar='',
            parser_class=CustomSubParser
        )

        self._commands = {}

        for definition in self._COMMANDS:
            command = definition.get('name')
            self._commands[command] = self._add_parser(subparser, **definition)


    @staticmethod
    def _split_at_string(args_list, string):
        try:
            index = args_list.index(string)
            return args_list[:index], args_list[index + 1 :]
        except ValueError:
            return args_list, []

    @staticmethod
    def _add_parser(subparser, **definitions):
        # Commands having additional arguments after the Jail name
        is_split_args = definitions.pop('split_args', False)

        # Additional positional arguments
        options_or_positional_args = definitions.pop('options_or_positional_args', [])

        # Never add help with the built-in add_help because it'll be
        # added below as needed
        definitions['add_help'] = False

        definitions['epilog'] = Message.DISCLAIMER
        definitions['exit_on_error'] = False

        func = definitions.pop('func', None)
        parser = subparser.add_parser(**definitions)
        parser.set_defaults(func=func)

        parser.set_defaults(is_split_args=is_split_args)

        parser.add_help = True
        parser.add_argument(
            '-h',
            '--help',
            help='Show this help message and exit',
            action='store_true'
        )

        for params in options_or_positional_args:
            name_or_flags = params.pop('name_or_flags', None)

            if isinstance(name_or_flags, list):
                parser.add_argument(*name_or_flags, **params)
                continue

            parser.add_argument(name_or_flags, **params)

        return parser


    @staticmethod
    def _init_config():
        config = KeyValueParser()
        config.init_defaults()

        return config


    @staticmethod
    def _get_all_names():
        try:
            return [jail_dir.name for jail_dir in Jailmaker.JAILS_DIR_PATH.iterdir()]
        except FileNotFoundError:
            return []


    def _show_verbose_help(self):
        """
        Shows the customized verbose help message
        """
        def _get_prepared_flags_and_args(flags_or_positional_args, usage_indent):
            prepared_flags = {
                'usage': [],
                'details': [],
                'padding': 0
            }

            prepared_args = {
                'usage': [],
                'details': [],
                'padding': 0
            }

            if not flags_or_positional_args:
                return prepared_flags, prepared_args

            for flag_or_args in flags_or_positional_args:
                name_or_flags = flag_or_args.get('name_or_flags')
                nargs = flag_or_args.get('nargs')
                help_text = flag_or_args.get('help') or ''

                styled_name_or_flags = name_or_flags

                if isinstance(name_or_flags, list):
                    styled_name_or_flags = ', '.join(styled_name_or_flags)
                    name_or_flags = name_or_flags[-1]

                is_flag = name_or_flags[0] == '-'
                is_optional = (is_flag and not flag_or_args.get('required')) or nargs in ['?', '*']
                wrapped_name_or_flag = f'[{name_or_flags}]' if is_optional else name_or_flags

                styled_name_or_flags = Message.get_styled(styled_name_or_flags, 'blue')
                padding = len(styled_name_or_flags) + 2

                if is_flag:
                    flag_action = flag_or_args.get('action')
                    flag_choices = flag_or_args.get('choices')
                    flag_input = ''

                    if flag_action != 'store_true':
                        if flag_choices:
                            flag_input = ', '.join(map(str, flag_choices))
                            flag_input = f'({flag_input})'
                        else:
                            flag_input = name_or_flags.replace('-', '').upper()

                        flag_input = f'{flag_input}  '

                        padding += len(flag_input)

                    prepared_flags['usage'].append(f'{usage_indent} {wrapped_name_or_flag}')
                    prepared_flags['details'].append({
                        'styled': f'{styled_name_or_flags} {flag_input}'.strip(),
                        'help': help_text,
                    })
                    prepared_flags['padding'] = max(prepared_flags['padding'], padding)
                    continue

                prepared_args['usage'].append(wrapped_name_or_flag)
                prepared_args['details'].append({
                    'styled': styled_name_or_flags,
                    'help': help_text,
                })
                prepared_args['padding'] = max(prepared_args['padding'], padding)

            return prepared_flags, prepared_args


        def _get_command_details(flag_or_arg_details, padding):
            if not flag_or_arg_details:
                return ''

            formatted_details = []

            for info in flag_or_arg_details:
                info['styled'] = info['styled'].ljust(padding)
                formatted_details.append(f"    {info['styled']}{info['help']}")

            return '\n'.join(formatted_details)

        def _get_commands():
            commands = []

            for command in self._COMMANDS:
                name = command.get('name')
                desc = command.get('help')

                usage = f'    {self.SCRIPT_NAME} {name}'
                usage_indent = ' ' * len(usage)

                flags, positional_args = _get_prepared_flags_and_args(
                    command.get('options_or_positional_args') or [],
                    usage_indent
                )

                name_styled = Message.get_styled(name, 'magenta', True)
                name_styled = name_styled.ljust(len(name_styled) + 4)
                desc_styled = Message.get_styled(desc, 'magenta', True)

                commands.append(f'  {name_styled}{desc_styled}')
                commands.append('')

                commands.append('  Usage:')
                usage_flags = '\n'.join(flags['usage']).lstrip()
                usage_args = ' '.join(positional_args['usage'])
                flags_or_args = f'{usage_flags}\n{usage_indent} {usage_args}'.strip()
                commands.append(f'{usage} {flags_or_args}\n')

                details = _get_command_details(flags['details'], flags['padding'])
                if details:
                    commands.append('  Options:')
                    commands.append(f"{details}\n")

                details = _get_command_details(positional_args['details'], positional_args['padding'])
                if details:
                    commands.append('  Arguments:')
                    commands.append(f"{details}\n")

                commands.append('')

            return '\n'.join(commands)


        help_msg = [
            'Description:',
            f'  {__doc__.strip()}',
            '',
            'Usage:',
            f'  {self.SCRIPT_NAME} [command] [-h] [-v]',
            '',
            'Options:',
            '  -h, --help\tShow this verbose help message and exit',
            "  -v, --version\tShow program's version number and exit",
            '',
            'Commands:',
            _get_commands(),
            Message.DISCLAIMER.strip(),
        ]

        print()
        print('\n'.join(help_msg))


    def show_help(self, **help_options):
        """
        Shows the simple or verbose help message
        """
        is_verbose = help_options.pop('verbose', False)

        if is_verbose:
            self._show_verbose_help()
            print()
            return 0

        print()
        self._parser.print_help()
        print()


    def show_help_on_misuse(self):
        """
        Shows the help message when a command wasn't executed correctly
        """

        # Ignore all args after the first '--'
        args_to_parse = self._split_at_string(sys.argv[1:], '--')[0]

        # Check for help
        if not any(item in args_to_parse for item in ['-h', '--help']):
            return

        # More than Likely the help output needs to be shown...
        try:
            args = vars(self._parser.parse_known_args(args_to_parse)[0])

            # Exit if a subparser wasn't invoked: jlmkr.py --help
            if args.get('help'):
                is_print_help = True
                command = args.get('command')
                jail_name = args.get('jail_name')
                is_split_args = args.get('is_split_args', False)

                # Edge case for some commands
                if is_split_args and jail_name:
                    # Ignore all args after the Jail name
                    args_to_parse = self._split_at_string(args_to_parse, jail_name)[0]

                    # Add back the jail_name as it may be a required
                    # positional to avoid the except clause below
                    args_to_parse += [jail_name]

                    # Parse one more time...
                    args = vars(self._parser.parse_known_args(args_to_parse)[0])

                    # then check if help is still in the remaining args
                    is_print_help = args.get('help')

                if is_print_help:
                    print()
                    self._commands[command].print_help()
                    print()
                    sys.exit()
        except ExceptionWithParser as e:
            # Print help output on error, e.g. due to:
            # "error: the following arguments are required"
            if e.parser.add_help:
                print()
                e.parser.print_help()
                print()
                sys.exit()


    def show_jails(self):
        """
        List all available and running Jail.
        """
        def _print_table(header, jails_list):
            # Find max width for each column
            widths = defaultdict(int)

            for jail_data in jails_list:
                for name in header:
                    value = jail_data.get(name)
                    value_width = 1 if isinstance(value, bool) else len(value)

                    widths[name] = max(widths[name], value_width, len(name))

            # Print header
            print(Message.get_styled(
                ' '.join(hdr.upper().ljust(widths[hdr]) for hdr in header),
                is_underline=True
            ))

            # Print rows
            for jail_data in jails_list:
                cols = []

                for name in header:
                    value = jail_data.get(name)
                    value_width = 1 if isinstance(value, bool) else len(value)

                    if isinstance(value, bool):
                        value = Message.getCheckOrTrue() if value else Message.getXOrFalse()

                    # Can't use ljust() here because of the use of the
                    # ANSI characters, so pad with spaces instead
                    cols.append(value + (' ' * (widths[name] - value_width)))

                print(' '.join(cols))


        jails = {}
        jail_names = self._get_all_names()

        if not jail_names:
            print('No Jails.')
            return 0

        # Get all Jails that are actively running
        running_machines = []

        try:
            machinectl = ['machinectl', 'list', '-o', 'json']
            json_data = subprocess.run(machinectl, capture_output=True, text=True)
            running_machines = json.loads(json_data.stdout.strip())
        except subprocess.CalledProcessError as e:
            Message.eprint(f'Failed to get list of Jails: {e}')
        except json.JSONDecodeError as e:
            Message.eprint(f'Error parsing JSON: {e}')

        # Index the machines that are running by their name because only
        # systemd-nspawn machines should be stored
        running_machines = {
            item['machine']: item for item in running_machines if item['service'] == 'systemd-nspawn'
        }

        for jail_name in jail_names:
            jails[jail_name] = {
                'name': jail_name,
                'running': False,
                'startup': False,
                'intel_gpu': False,
                'nvidia_gpu': False,
                'distro': False,
                'release': False,
                'cloud': False,
                'address(es)': False,
            }

            jail = jails[jail_name]

            config = self._init_config()
            config.parse_config_file(System.get_jail_config_path(jail_name))

            if config:
                jail['cloud'] = config.my_getboolean('cloud')
                jail['startup'] = config.my_getboolean('startup')
                jail['intel_gpu'] = config.my_getboolean('gpu_passthrough_intel')
                jail['nvidia_gpu'] = config.my_getboolean('gpu_passthrough_nvidia')

            if jail_name not in running_machines:
                # Manually parse os-release
                os_info = System.get_jail_os_info(jail_name)

                jail['distro'] = (os_info.get('ID') or False).title()

                version = os_info.get('VERSION_ID') or os_info.get('VERSION_CODENAME')
                jail['release'] = (version or False).title()
                continue

            machine = running_machines[jail_name]

            # Augment the dict with output from machinectl
            jail['running'] = True
            jail['distro'] = (machine['os'] or False).title()
            jail['release'] = (machine['version'] or False).title()
            jail['address(es)'] = False

            addresses = machine.get('addresses')

            if not addresses:
                continue

            addresses = addresses.split('\n')

            num_extra = len(addresses) - 1
            jail['address(es)'] = addresses[0] + (f' + {num_extra}' if num_extra else '')

        print()
        _print_table(
            [
                'name',
                'running',
                'startup',
                'intel_gpu',
                'nvidia_gpu',
                'distro',
                'release',
                'cloud',
                'address(es)',
            ],
            sorted(jails.values(), key=lambda x: x['name'])
        )
        print()

        return 0


    def startup(self):
        """
        Start all Jails that are configured with the startup flag.
        """
        is_fail = False

        for jail_name in self._get_all_names():
            config = self._init_config()
            config.parse_config_file(System.get_jail_config_path(jail_name))

            if config and config.my_getboolean('startup') and Jail(jail_name).start() != 0:
                is_fail = True

        return 1 if is_fail else 0


    def run(self):
        # Exit on parse errors (e.g. missing positional args)
        for command in self._commands:
            self._commands[command].exit_on_error = True

        # Parse to find command and function and ignore unknown args,
        # which may be present, such as args intended to pass through to
        # systemd-run
        args = vars(self._parser.parse_known_args()[0])
        command = args.pop('command', None)
        jail_name = args.get('jail_name')
        is_split_args = args.get('is_split_args', False)

        # Start over with original args
        args_to_parse = sys.argv[1:]

        if not command:
            # Parse args and show error for unknown args
            self._parser.parse_args(args_to_parse)

            if Message.confirm('Create a new Jail?', 'y'):
                print()
                sys.exit(Jail().create())

            print()
            self._parser.print_help()
            print()
            sys.exit()

        if is_split_args and jail_name:
            jlmkr_args, remaining_args = self._split_at_string(args_to_parse, jail_name)

            if remaining_args and remaining_args[0] != '--':
                # Add '--' after the Jail name to ensure further args
                #
                # Example:
                # --help or --version, are captured as
                # systemd_nspawn_user_args
                args_to_parse = jlmkr_args + [jail_name, '--'] + remaining_args

        # Parse args again, but show error for unknown args
        args = vars(self._parser.parse_args(args_to_parse))

        # Clean the args
        args.pop('help', None)
        args.pop('command', None)
        args.pop('is_split_args', None)
        func = args.pop('func', None)

        if not func:
            Message.fail(f'No function defined for {command}')

        sys.exit(func(**args))


def main():
    jailmaker = Jailmaker()

    if jailmaker.SCRIPT_PATH.stat().st_uid != 0:
        fix_it = Message.get_styled(
            f'Fix it manually with: `sudo chown root {jailmaker.SCRIPT_PATH}`',
            'yellow'
        )

        Message.fail(dedent(
            f"""
            {jailmaker.SCRIPT_NAME} must be owned by root... 
            
            {fix_it}.
            """
        ))

    if os.getuid() != 0:
        jailmaker.show_help()

        print()
        Message.fail(f'{jailmaker.SCRIPT_NAME} must be run as root.\n')

    # Set appropriate permissions (if not already set) for this file,
    # since it's executed as root
    jailmaker.SCRIPT_PATH.chmod(0o760)

    jailmaker.show_help_on_misuse()
    jailmaker.run()


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
