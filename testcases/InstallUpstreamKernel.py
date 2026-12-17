
#!/usr/bin/env python3
# OpenPOWER Automated Test Project
#
# Contributors Listed Below - COPYRIGHT 2018
# [+] International Business Machines Corp.
#
# Licensed under the Apache License, Version 2.0
# You may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import unittest
import os
import time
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

        if not self.repo:
            self.fail("Provide git repo of kernel to install")

        if not (
            self.conf.args.host_ip
            and self.conf.args.host_user
            and self.conf.args.host_password
        ):
            self.fail(
                "Provide host ip user details refer, "
                "--host-{ip,user,password}"
            )

        if self.disk:
            op_iu = InstallUtil()
            self.cv_SYSTEM.goto_state(OpSystemState.PETITBOOT_SHELL)
            log.debug("Set given disk as default bootable disk")
            op_iu.set_bootable_disk(self.disk)

        self.console_thread = OpSOLMonitorThread(1, "console")

    def runTest(self):

        def is_url(path):
            valid_schemes = ["http", "https", "git", "ftp"]
            return urlparse(path).scheme in valid_schemes

        self.cv_SYSTEM.goto_state(OpSystemState.OFF)
        self.cv_SYSTEM.goto_state(OpSystemState.OS)

        self.console_thread.start()

        try:
            con = self.cv_SYSTEM.cv_HOST.get_ssh_connection()

            # --------------------------------------------------
            # Capture original kernel information
            # --------------------------------------------------

            original_running_kernel = con.run_command(
                "uname -r"
            )[-1].strip()

            os_info = con.run_command(
                "source /etc/os-release && echo $ID"
            )[-1].strip().strip('"')

            log.info("Detected target OS: %s", os_info)

            if os_info == "rhel" or os_info == "fedora":
                self.bootloader = "grubby"
            elif os_info == "sles":
                self.bootloader = "grub2"
            else:
                self.skipTest("Unsupported OS: %s" % os_info)

            log.info(
                "Original default kernel: %s",
                original_running_kernel
            )

            # --------------------------------------------------
            # Detect online CPUs
            # --------------------------------------------------

            try:
                onlinecpus = int(
                    con.run_command(
                        "lscpu --online -e | wc -l"
                    )[-1].strip()
                )
            except Exception:
                log.warning("Unable to detect online CPUs, using 20")
                onlinecpus = 20

            # --------------------------------------------------
            # Clone Linux repository
            # --------------------------------------------------

            log.info("Downloading Linux kernel source")

            linux_path = os.path.join(self.home, "linux")

            con.run_command(
                "[ -d '%s' ] || mkdir -p '%s'" %
                (self.home, self.home)
            )

            con.run_command(
                "rm -rf '%s'" % linux_path,
                timeout=120
            )

            con.run_command(
                "cd '%s' && git clone --depth 1 %s -b %s linux" %
                (self.home, self.repo, self.branch),
                timeout=self.host_cmd_timeout
            )

            # Verify source directory
            con.run_command(
                "cd '%s' && pwd && test -f Makefile" % linux_path
            )

            
            # --------------------------------------------------
            # Download and apply patches
            # --------------------------------------------------

            if self.msg_id:

                log.info("Getting upstream patches")

                con.run_command(
                    "cd '%s' && "
                    "rm -rf .git/rebase-apply patches && "
                    "mkdir -p patches" % linux_path
                )

                msg_ids = self.msg_id.split()

                for msg_id in msg_ids:

                    log.info("Getting patch: %s", msg_id)

                    con.run_command(
                        "cd '%s' && b4 am %s --outdir patches" %
                        (linux_path, msg_id),
                        timeout=120
                    )

                # Verify b4 generated at least one .mbx file
                con.run_command(
                    "cd '%s' && "
                    "test -n \"$(find patches -maxdepth 1 "
                    "-type f -name '*.mbx' -print -quit)\" || "
                    "{ echo 'ERROR: No .mbx files generated by b4'; "
                    "exit 1; }" % linux_path
                )

                log.info("Applying patches")

                try:
                    con.run_command(
                        "cd '%s' && git am patches/*.mbx" % linux_path,
                        timeout=self.host_cmd_timeout
                    )

                    log.info("All upstream patches applied successfully.")

                except Exception:
                    log.exception("Failed to apply upstream kernel patch.")

                    log.error("Patch IDs: %s", self.msg_id)
                    log.error("Kernel repository: %s", self.repo)
                    log.error("Kernel branch: %s", self.branch)
                    log.error("Kernel source directory: %s", linux_path)

                    # Collect Git status
                    try:
                        output = con.run_command(
                            "cd '%s' && git status --short --branch" %
                            linux_path
                        )
                        log.error("Git status:\n%s", output)

                    except Exception:
                        log.exception("Unable to collect Git status")

                    # Collect failed patch details
                    try:
                        output = con.run_command(
                            "cd '%s' && git am --show-current-patch=diff" %
                            linux_path
                        )
                        log.error("Failed patch details:\n%s", output)

                    except Exception:
                        log.exception("Unable to collect failed patch details")

                    # Abort failed git am operation
                    try:
                        con.run_command(
                            "cd '%s' && git am --abort" % linux_path
                        )
                        log.info("Aborted failed git am operation.")

                    except Exception:
                        log.exception("Unable to abort git am operation")

                    # Stop testcase and preserve original exception
                    raise


            # --------------------------------------------------
            # Kernel configuration
            # --------------------------------------------------

            if self.config_path:

                log.info(
                    "Using external kernel config: %s",
                    self.config_path
                )

                if is_url(self.config_path):

                    con.run_command(
                        "cd '%s' && wget -O .config '%s'" %
                        (linux_path, self.config_path),
                        timeout=120
                    )

                else:

                    self.cv_HOST.copy_test_file_to_host(
                        self.config_path,
                        dstdir=os.path.join(linux_path, ".config")
                    )

                # Verify external config exists
                con.run_command(
                    "cd '%s' && test -s .config" % linux_path
                )

            else:

                log.info(
                    "Using ppc64_defconfig with ppc64le config fragment"
                )

                con.run_command(
                    "cd '%s' && make ARCH=powerpc ppc64_defconfig" %
                    linux_path,
                    timeout=120
                )

                con.run_command(
                    "cd '%s' && "
                    "scripts/kconfig/merge_config.sh -m .config "
                    "arch/powerpc/configs/ppc64le.config" % linux_path,
                    timeout=120
                )

            # --------------------------------------------------
            # Apply custom local version
            # --------------------------------------------------

            if self.msg_id:

                con.run_command(
                    "cd '%s' && "
                    "scripts/config --file .config "
                    "--set-str LOCALVERSION '-custom-patch'" %
                    linux_path
                )

            # --------------------------------------------------
            # Apply user-supplied kernel config options
            # --------------------------------------------------

            if self.config_options:

                for line in self.config_options.split():

                    line = line.strip()

                    if not line or line.startswith("#"):
                        continue

                    if "=" not in line:
                        raise ValueError(
                            "Invalid kernel config option: %s. "
                            "Expected CONFIG_OPTION=y/m/d" % line
                        )

                    option, value = line.split("=", 1)

                    option = option.strip()
                    value = value.strip().lower()

                    # Validate option name before using it in shell command
                    if (
                        not option.startswith("CONFIG_")
                        or not option[len("CONFIG_"):].replace(
                            "_", ""
                        ).isalnum()
                    ):
                        raise ValueError(
                            "Invalid kernel config option: %s" % option
                        )

                    if not value:
                        raise ValueError(
                            "Empty value provided for %s" % option
                        )

                    if value == "y":
                        command = "scripts/config --enable %s" % option

                    elif value == "m":
                        command = "scripts/config --module %s" % option

                    elif value == "d":
                        command = "scripts/config --disable %s" % option

                    else:
                        # Support direct values such as 250, 256, 18, etc.
                        command = "scripts/config --set-val %s '%s'" % (
                            option, value
                        )

                    log.info(
                        "Applying kernel config: %s=%s",
                        option,
                        value
                    )

                    con.run_command(
                        "cd '%s' && %s" % (linux_path, command)
                    )

            # --------------------------------------------------
            # Finalize kernel configuration
            # --------------------------------------------------

            con.run_command(
                "cd '%s' && make ARCH=powerpc olddefconfig" %
                linux_path,
                timeout=120
            )

            log.info("Kernel configuration completed")

            # --------------------------------------------------
            # Build kernel
            # --------------------------------------------------

            log.info("Building kernel")

            con.run_command(
                "cd '%s' && make -j %d" %
                (linux_path, onlinecpus),
                timeout=self.host_cmd_timeout
            )

            log.info("Building kernel modules")

            con.run_command(
                "cd '%s' && make modules -j %d" %
                (linux_path, onlinecpus),
                timeout=self.host_cmd_timeout
            )

            # --------------------------------------------------
            # Install modules
            # --------------------------------------------------

            log.info("Installing kernel modules")

            con.run_command(
                "cd '%s' && make modules_install" % linux_path,
                timeout=self.host_cmd_timeout
            )

            # --------------------------------------------------
            # Install kernel
            # --------------------------------------------------

            log.info("Installing kernel")

            con.run_command(
                "cd '%s' && make install" % linux_path,
                timeout=self.host_cmd_timeout
            )

            # --------------------------------------------------
            # Get expected kernel version
            # --------------------------------------------------

            expected_kernel = con.run_command(
                "cd '%s' && cat include/config/kernel.release" %
                linux_path
            )[-1].strip()

            log.info(
                "Expected upstream kernel version: %s",
                expected_kernel
            )
            
            # --------------------------------------------------
            # Save kernel configuration in /boot
            # --------------------------------------------------

            config_backup = "/boot/config-%s" % expected_kernel

            log.info(
                "Saving kernel configuration to %s",
                config_backup
            )

            con.run_command(
                "cp '%s/.config' '%s' && "
                "chmod 0644 '%s' && "
                "test -s '%s'" %
                (
                    linux_path,
                    config_backup,
                    config_backup,
                    config_backup
                )
            )

            log.info(
                "Kernel configuration saved successfully: %s",
                config_backup
            )
            
            # --------------------------------------------------
            # Normal reboot
            # --------------------------------------------------

            if not self.use_kexec:

                if self.bootloader == "grubby":

                    # ------------------------------------------
                    # RHEL / Fedora
                    # ------------------------------------------

                    kernel_image = "/boot/vmlinuz-%s" % expected_kernel

                    con.run_command(
                        "test -s '%s'" % kernel_image
                    )

                    # Append kernel command-line parameters.
                    if self.append_kernel_cmdline:
                        con.run_command(
                            "grubby --update-kernel='%s' --args='%s'" %
                            (kernel_image, self.append_kernel_cmdline)
                        )

                    # Get the GRUB entry ID for the upstream kernel.
                    grub_info = con.run_command(
                        "grubby --info='%s'" % kernel_image
                    )

                    entry_id = None

                    for line in grub_info:
                        line = line.strip()

                        if line.startswith("id="):
                            entry_id = (
                                line.split("=", 1)[1]
                                .strip()
                                .strip('"')
                                .rstrip(";")
                            )
                            break

                    if not entry_id:
                        self.fail(
                            "Unable to identify GRUB entry for kernel %s" %
                            expected_kernel
                        )

                    log.info(
                        "RHEL/Fedora upstream kernel GRUB entry ID: %s",
                        entry_id
                    )

                elif self.bootloader == "grub2":

                    # ------------------------------------------
                    # SLES
                    # ------------------------------------------

                    # Append kernel command-line parameters.
                    if self.append_kernel_cmdline:
                        for option in self.append_kernel_cmdline.split():
                            con.run_command(
                                "update-bootloader --add-option='%s'" % option
                            )

                    # Regenerate GRUB configuration unconditionally.
                    log.info("Regenerating SLES GRUB configuration")
                
                    con.run_command(
                        "update-bootloader --config",
                        timeout=120
                    )

                    # Read the generated GRUB configuration.
                    grub_cfg = con.run_command(
                        "cat /boot/grub2/grub.cfg"
                    )

                    submenu_id = None
                    kernel_entry_id = None
                    submenu_depth = 0
                    inside_advanced_submenu = False

                    for line in grub_cfg:
                        stripped = line.strip()

                        # Find the Advanced options submenu.
                        if (
                            not inside_advanced_submenu
                            and stripped.startswith("submenu ")
                            and "Advanced options" in stripped
                        ):
                            parts = stripped.split(
                                "$menuentry_id_option", 1
                            )

                            if len(parts) > 1:
                                submenu_id = (
                                    parts[1].strip()
                                    .split()[0]
                                    .strip("'\"")
                                )

                                inside_advanced_submenu = True
                                submenu_depth = (
                                    stripped.count("{")
                                    - stripped.count("}")
                                )

                            continue

                        if inside_advanced_submenu:
    
                            # Select only the normal upstream kernel entry.
                            if (
                                stripped.startswith("menuentry ")
                                and "with Linux %s'" % expected_kernel in stripped
                                and ".old" not in stripped
                                and "recovery mode" not in stripped
                            ):
                                parts = stripped.split(
                                    "$menuentry_id_option", 1
                                )
                        
                                if len(parts) > 1:
                                    kernel_entry_id = (
                                        parts[1].strip()
                                        .split()[0]
                                        .strip("'\"")
                                    )
                        
                                    log.info(
                                        "Found normal SLES upstream kernel entry: %s",
                                        kernel_entry_id
                                    )
                        
                            submenu_depth += (
                                stripped.count("{")
                                - stripped.count("}")
                            )
                        
                            if submenu_depth <= 0:
                                break

                    if not submenu_id:
                        self.fail(
                            "Unable to find SLES Advanced options submenu"
                        )

                    if not kernel_entry_id:
                        self.fail(
                            "Unable to find SLES kernel entry for %s "
                            "inside Advanced options" % expected_kernel
                        )

                    entry_id = "%s>%s" % (
                        submenu_id,
                        kernel_entry_id
                    )

                    log.info(
                        "SLES upstream kernel GRUB entry: %s",
                        entry_id
                    )

                else:
                    self.fail(
                        "Unsupported bootloader: %s" % self.bootloader
                    )

                # ------------------------------------------
                # Select upstream kernel for the next boot only
                # ------------------------------------------

                log.info(
                    "Setting upstream kernel for next boot: %s",
                    expected_kernel
                )

                con.run_command(
                    "grub2-reboot '%s'" % entry_id
                )

                # Verify one-time boot selection.
                grub_env = con.run_command(
                    "grub2-editenv list"
                )

                log.info(
                    "GRUB environment after one-time boot selection: %s",
                    grub_env
                )

                if not any(
                    line.strip().startswith("next_entry=")
                    for line in grub_env
                ):
                    self.fail(
                        "GRUB next_entry was not set. "
                        "Unable to confirm one-time kernel selection."
                    )

                # ------------------------------------------
                # Reboot
                # ------------------------------------------

                boot_cmd = "reboot"

                log.info("Syncing filesystem before reboot")
                con.run_command("sync", timeout=120)

                self.console_thread.console_terminate()
                self.cv_SYSTEM.util.build_prompt()
                self.console_thread.console_terminate()
                con.close()

                raw_pty = None

                for i in range(5):
                    raw_pty = self.wait_for(
                        self.cv_SYSTEM.console.get_console,
                        timeout=20
                    )

                    if raw_pty is not None:
                        break

                    log.warning(
                        "Console not available. Retry %d/5",
                        i + 1
                    )

                if raw_pty is None:
                    self.fail(
                        "Unable to obtain LPAR console for reboot"
                    )

                log.info("Initiating OS-level reboot: %s", boot_cmd)

                raw_pty.sendline(boot_cmd)
                raw_pty.expect("login:", timeout=600)
                raw_pty.close()

                con = self.cv_SYSTEM.cv_HOST.get_ssh_connection()

                res = con.run_command("uname -r")[-1].strip()

                log.info(
                    "Installed upstream kernel version: %s",
                    res
                )

                if res != expected_kernel:
                    self.fail(
                        "Kernel boot verification failed. "
                        "Expected: %s, Running: %s" %
                        (expected_kernel, res)
                    )
                    
            # --------------------------------------------------
            # Kexec
            # --------------------------------------------------

            else:

                cmdline = con.run_command(
                    "cat /proc/cmdline"
                )[-1].strip()

                if self.append_kernel_cmdline:
                    cmdline += " %s" % self.append_kernel_cmdline

                initrd_file = con.run_command(
                    "ls -l /boot/initr*-%s.img" % expected_kernel
                )[-1].split()[-1]

                kexec_cmdline = (
                    'kexec --initrd %s --command-line="%s" '
                    '/boot/vmlinuz-%s -l'
                    % (
                        initrd_file,
                        cmdline,
                        expected_kernel
                    )
                )

                # Preserve currently running kernel as default recovery entry
                con.run_command(
                    'grubby --set-default /boot/vmlinuz-$(uname -r)'
                )

                log.info("Loading upstream kernel using kexec")

                con.run_command(
                    kexec_cmdline,
                    timeout=self.host_cmd_timeout
                )

                log.info("Syncing filesystem before kexec")

                con.run_command("sync", timeout=120)

                self.console_thread.console_terminate()
                con.close()

                raw_pty = self.cv_SYSTEM.console.get_console()
                raw_pty.sendline("kexec -e")

        except Exception as e:
            log.error("Kernel installation or reboot failed: %s", e)
            raise

        finally:
            if (
                hasattr(self, "console_thread")
                and self.console_thread.is_alive()
            ):
                log.info("Stopping SOL monitoring thread")

                self.console_thread.console_terminate()
                self.console_thread.join(timeout=65)

                if self.console_thread.is_alive():
                    log.warning(
                        "SOL monitoring thread did not terminate "
                        "within 65 seconds"
                    )
                else:
                    log.info("SOL monitoring thread terminated successfully")

    def wait_for(self, func, timeout, first=0.0, step=1.0,
            text=None, args=None, kwargs=None):

            args = args or []
            kwargs = kwargs or {}
        
            start_time = time.monotonic()
            end_time = start_time + timeout
        
            time.sleep(first)
        
            while time.monotonic() < end_time:
                if text:
                    log.debug(
                        "%s (%.9f secs)",
                        text,
                        time.monotonic() - start_time
                    )
        
                output = func(*args, **kwargs)
        
                if output:
                    return output
        
                time.sleep(step)
        
            return None
