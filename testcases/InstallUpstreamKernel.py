#!/usr/bin/env python3
# OpenPOWER Automated Test Project
#
# Contributors Listed Below - COPYRIGHT 2018
# [+] International Business Machines Corp.
#
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or
# implied. See the License for the specific language governing
# permissions and limitations under the License.
#

import unittest
import os
import time

try:
    from urllib.parse import urlparse
except ImportError:
    from urllib.parse import urlparse

import OpTestConfiguration
import OpTestLogger
from common.OpTestSystem import OpSystemState
from common.OpTestSOL import OpSOLMonitorThread
from common.OpTestInstallUtil import InstallUtil

log = OpTestLogger.optest_logger_glob.get_logger(__name__)


class InstallUpstreamKernel(unittest.TestCase):
    def setUp(self):
        self.conf = OpTestConfiguration.conf
        self.cv_HOST = self.conf.host()
        self.cv_SYSTEM = self.conf.system()
        self.host_cmd_timeout = self.conf.args.host_cmd_timeout
        self.repo = self.conf.args.git_repo
        self.branch = self.conf.args.git_branch
        self.home = self.conf.args.git_home
        self.config = self.conf.args.git_repoconfig
        self.config_path = self.conf.args.git_repoconfigpath
        self.disk = self.conf.args.host_scratch_disk
        self.msg_id = self.conf.args.message_id
        self.use_kexec = self.conf.args.use_kexec
        self.config_options = self.conf.args.kernel_config_options
        self.append_kernel_cmdline = self.conf.args.append_kernel_cmdline
        if self.config_path:
            self.config = "olddefconfig"
        if not self.repo:
            self.fail("Provide git repo of kernel to install")
        if not (self.conf.args.host_ip and self.conf.args.host_user and self.conf.args.host_password):
            self.fail(
                "Provide host ip user details refer, --host-{ip,user,password}")
        if self.disk:
            OpIU = InstallUtil()
            self.cv_SYSTEM.goto_state(OpSystemState.PETITBOOT_SHELL)
            log.debug("Set given disk as default bootable disk")
            OpIU.set_bootable_disk(self.disk)
        self.console_thread = OpSOLMonitorThread(1, "console")

    def runTest(self):
        def is_url(path):
            '''
            param path: path to download
            return: boolean True if given path is url False Otherwise
            '''
            valid_schemes = ['http', 'https', 'git', 'ftp']
            if urlparse(path).scheme in valid_schemes:
                return True
            return False
        self.cv_SYSTEM.goto_state(OpSystemState.OFF)
        self.cv_SYSTEM.goto_state(OpSystemState.OS)
        self.console_thread.start()
        try:
            con = self.cv_SYSTEM.cv_HOST.get_ssh_connection()
            
            # Capture original kernel information BEFORE installing upstream kernel
            original_running_kernel = con.run_command("uname -r")[-1].strip()

            # Detect target OS
            
            os_info = con.run_command(
                                "source /etc/os-release && echo $ID")[-1].strip().strip('"')

            log.info("Detected target OS: %s", os_info)

            if os_info in ['rhel', 'sles', 'ubuntu']:
                original_default_kernel = con.run_command(
                            "grubby --default-kernel")[-1].strip()
            else:
                raise self.skipTest("Unsupported OS: %s" % os_info)


            log.info("Original running kernel: %s", original_running_kernel)
            log.info("Original default kernel: %s", original_default_kernel)

            try:
                onlinecpus = int(con.run_command(
                    "lscpu --online -e|wc -l")[-1])
            except Exception:
                onlinecpus = 20
            
            log.debug("Downloading linux kernel")
            # Compile and install given kernel
            linux_path = os.path.join(self.home, "linux")
            con.run_command("[ -d %s ] || mkdir -p %s" %
                            (self.home, self.home))
            con.run_command("if [ -d %s ];then rm -rf %s;fi" %
                            (linux_path, linux_path), timeout=120)
            con.run_command("cd %s && git clone --depth 1  %s -b %s linux" %
                            (self.home, self.repo, self.branch), timeout=self.host_cmd_timeout)
            con.run_command("cd %s" % linux_path)
            con.run_command("make ARCH=powerpc ppc64_defconfig ppc64le.config", timeout=120)

            if self.msg_id:
                log.debug("Getting the patches")

                con.run_command("rm -rf .git/rebase-apply")
                con.run_command("rm -rf patches")
                con.run_command("mkdir -p patches")

                msg_ids = self.msg_id.split()

                for msg_id in msg_ids:
                    log.debug("Getting patch: %s", msg_id)

                    con.run_command(
                            "b4 am %s --outdir patches" % msg_id, timeout=120)

                    # Verify b4 generated patch files
                    con.run_command(
                        "cd %s && ls patches/*.mbx >/dev/null 2>&1 || "
                        "{ echo 'ERROR: No .mbx files generated by b4'; exit 1; }"
                        % linux_path
                    )

                log.debug("Applying the patches")
                con.run_command("git am patches/*.mbx")

            # Load external config if provided.
            # Otherwise, retain the ppc64le_defconfig generated above.
            if self.config_path:
                log.debug("Using external kernel config: %s", self.config_path)
            
                if is_url(self.config_path):
                    con.run_command(
                        "cd %s && wget -O .config '%s'" %
                        (linux_path, self.config_path),
                        timeout=120
                    )
                else:
                    self.cv_HOST.copy_test_file_to_host(
                        self.config_path,
                        dstdir=os.path.join(linux_path, ".config")
                    )
            else:
                log.debug("Using default ppc64le_defconfig")
            
            # Apply custom local version
            if self.msg_id:
                con.run_command(
                    'cd %s && scripts/config --file .config '
                    '--set-str LOCALVERSION "-custom-patch"' % linux_path
                )
            
            
            if config_options:
                for line in self.config_options.splitlines():
                    line = line.strip()
            
                    if not line or line.startswith("#"):
                        continue
            
                    if "=" not in line:
                        raise ValueError(
                            "Invalid kernel config option: %s. Expected CONFIG_OPTION=y/m/d"
                            % line
                        )
            
                    option, value = line.split("=", 1)
                    option = option.strip()
                    value = value.strip().lower()
            
                    # Validate option name before using it in a shell command
                    if (not option.startswith("CONFIG_") or
                            not option[len("CONFIG_"):].replace("_", "").isalnum()):
                        raise ValueError(
                            "Invalid kernel config option: %s" % option
                        )
            
                    if value == "y":
                        command = "scripts/config --enable %s" % option
                    elif value == "m":
                        command = "scripts/config --module %s" % option
                    elif value == "d":
                        command = "scripts/config --disable %s" % option
                    else:
                        raise ValueError(
                            "Invalid value '%s' for %s. Supported values: y, m, d"
                            % (value, option)
                        )
            
                    log.debug("Applying kernel config: %s=%s", option, value)
            
                    # Execute the command (your earlier code was missing this)
                    con.run_command(
                        "cd %s && %s" % (linux_path, command)
                    )
            
            # Normalize the final configuration after all overrides
            con.run_command(
                "cd %s && make olddefconfig" % linux_path,
                timeout=120
            )
            
            log.debug("Kernel configuration completed")

            # Compile kernel, make and install module
            log.debug("Compile and install linux kernel")

            log.info("Building kernel")
            con.run_command(
                "cd %s && make -j %d" % (linux_path, onlinecpus),
                timeout=self.host_cmd_timeout
            )

            log.info("Building kernel modules")
            con.run_command(
                "cd %s && make modules -j %d" % (linux_path, onlinecpus),
            timeout=self.host_cmd_timeout
            )

            log.info("Installing kernel modules")
            con.run_command(
                "cd %s && make modules_install" % linux_path,
                timeout=self.host_cmd_timeout
            )

            log.info("Installing kernel")
            con.run_command(
                "cd %s && make install" % linux_path,
                timeout=self.host_cmd_timeout
            )

            expected_kernel = con.run_command("cat %s/include/config/kernel.release" % linux_path)[-1].strip()

            log.info("Expected upstream kernel version: %s", expected_kernel)

            if not self.use_kexec:

                grubby_cmd = (
                    'grubby --set-default /boot/vmlinuz-%s' % expected_kernel
                )
            
                if self.append_kernel_cmdline:
                    grubby_cmd += ' --args="%s"' % self.append_kernel_cmdline
            
                con.run_command(grubby_cmd)
            
                log.info("Syncing filesystem before LPAR shutdown")
                con.run_command("sync", timeout=120)
            
                self.console_thread.console_terminate()
                con.close()
            
                log.info("Rebooting LPAR")
                self.cv_SYSTEM.goto_state(OpSystemState.OFF)
                self.cv_SYSTEM.goto_state(OpSystemState.OS)
            
            else:
            
                cmdline = con.run_command("cat /proc/cmdline")[-1]
            
                if self.append_kernel_cmdline:
                    cmdline += " %s" % self.append_kernel_cmdline
            
                initrd_file = con.run_command(
                    "ls -l /boot/initr*-%s.img" % expected_kernel
                )[-1].split(" ")[-1]
            
                kexec_cmdline = (
                    'kexec --initrd %s --command-line="%s" '
                    '/boot/vmlinuz-%s -l'
                    % (initrd_file, cmdline, expected_kernel)
                )
            
                # Preserve currently running kernel as default recovery entry.
                con.run_command(
                    'grubby --set-default /boot/vmlinuz-$(uname -r)'
                )
            
                con.run_command(kexec_cmdline)
            
                log.info("Syncing filesystem before kexec")
                con.run_command("sync", timeout=120)
            
                self.console_thread.console_terminate()
                con.close()
            
                raw_pty = self.cv_SYSTEM.console.get_console()
                raw_pty.sendline("kexec -e")
        except Exception as e:
            log.error("Kernel installation failed: %s", e)
            raise

