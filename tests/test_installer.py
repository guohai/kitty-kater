"""The curl installer and the setup report it prints."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from kitty_kater.setup_check import BEGIN, END, WRAPPER_MARKER, own_command, report, shortcut_block

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = (ROOT / "install.sh").read_text()


def git(directory, *arguments):
    return subprocess.run(["git", "-C", str(directory), "-c", "user.name=test", "-c", "user.email=test@test",
                           *arguments], check=True, capture_output=True, text=True).stdout


class HomePageTests(unittest.TestCase):
    def test_the_home_page_shows_the_readme_install_command(self):
        command = re.search(r"^curl -fsSL \S+ \| sh$", (ROOT / "README.md").read_text(), re.M).group(0)
        page = (ROOT / "site/index.html").read_text()
        shown = [re.sub(r"<[^>]+>", "", code) for code in re.findall(r'<code id="cmd\d?">(.*?)</code>', page)]
        self.assertEqual(shown, [command, command])
        self.assertEqual(len(re.findall(r'data-copy="cmd\d?"', page)), 2)


class SetupReportTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.root = self.folder / "app"
        (self.root / "kittens").mkdir(parents=True)
        self.conf = self.folder / "kitty"
        self.conf.mkdir()

    def report(self, conf="", env=None, mac=True, on_path=True, dotenv="KTM_API_KEY=k\n", command=None):
        (self.conf / "kitty.conf").write_text(conf)
        (self.root / ".env").write_text(dotenv)
        return report(root=self.root, config_dir=self.conf, env=env or {}, mac=mac, python="/usr/bin/python3",
                      kitty="/k/kitty", clip2png="/c/clip2png", command=command or str(self.folder / "bin/kitty-kater"),
                      on_path=on_path, source="v0.7.0")

    def block(self, mac=True):
        return "\n".join(shortcut_block(self.root, "/usr/bin/python3", "/k/kitty", "/c/clip2png", mac))

    def test_a_fresh_kitty_conf_gets_remote_control_and_the_shortcuts(self):
        text = self.report()
        self.assertIn("allow_remote_control socket-only", text)
        self.assertIn("listen_on unix:/tmp/kitty-{kitty_pid}", text)
        self.assertIn(f"map ctrl+alt+cmd+e kitten {self.root}/kittens/explain_shell_command.py /usr/bin/python3", text)
        self.assertIn("--clip2png /c/clip2png", text)
        self.assertIn("quit and reopen kitty", text)
        self.assertNotIn("Everything is set up", text)

    def test_a_finished_setup_says_so_and_how_to_start(self):
        text = self.report("allow_remote_control socket-only\nlisten_on unix:/tmp/k\n" + self.block() + "\n")
        self.assertIn("Everything is set up.", text)
        self.assertIn("1. Start it in a kitty tab.", text)
        self.assertIn("    kitty-kater --keep-awake --shell-failure-help", text)

    def test_own_keys_and_python_count_as_set_up(self):
        mine = "\n".join(line.replace("ctrl+alt+cmd", "f1").replace("/usr/bin/python3", "/opt/py/python3")
                         for line in self.block().splitlines()[1:-1])
        self.assertIn("Everything is set up.", self.report("allow_remote_control yes\nlisten_on x\n" + mine))
        without_tab_bar = "\n".join(line for line in mine.splitlines() if "toggle_tab_bar" not in line)
        self.assertIn("# BEGIN kitty-kater", self.report("allow_remote_control yes\nlisten_on x\n" + without_tab_bar))

    def test_settings_in_an_included_file_count(self):
        (self.conf / "extra.conf").write_text("allow_remote_control yes\nlisten_on unix:/tmp/k\n")
        text = self.report("include extra.conf\n" + self.block() + "\n")
        self.assertIn("Everything is set up.", text)

    def test_the_last_setting_wins_like_in_kitty(self):
        text = self.report("allow_remote_control yes\nallow_remote_control no\nlisten_on x\n" + self.block())
        self.assertIn("allow_remote_control socket-only", text)

    def test_shortcuts_from_an_older_install_are_listed_for_removal(self):
        old = ("# BEGIN kitty-tab-monitor clipboard upload\n"
               "map ctrl+alt+cmd+v kitten /old/kitty-tab-monitor/kittens/copy_clipboard_to_agent.py\n"
               "# END kitty-tab-monitor clipboard upload\n"
               "map ctrl+alt+cmd+e kitten /old/kitty-tab-monitor/kittens/explain_shell_command.py\n")
        text = self.report("allow_remote_control socket-only\nlisten_on x\n" + old + self.block())
        self.assertIn("Remove these older lines:", text)
        for number in (3, 4, 5, 6):
            self.assertIn(f"kitty.conf:{number}  ", text)
        self.assertIn("reload the configuration", text)
        self.assertNotIn("Add these lines", text)

    def test_missing_key_password_and_path_are_explained(self):
        text = self.report("allow_remote_control password\nlisten_on x\n" + self.block(), dotenv="",
                           on_path=False, env={"SHELL": "/bin/zsh"})
        self.assertIn("Then set KTM_API_KEY, KTM_BASE_URL, and KTM_MODEL in it.", text)
        self.assertIn("Set KITTY_RC_PASSWORD", text)
        self.assertIn(f'export PATH="{self.folder / "bin"}:$PATH"', text)
        self.assertIn(f"    {self.folder / 'bin/kitty-kater'} --dry-run", text)

    def test_a_clone_is_run_through_run_sh_without_a_path_change(self):
        run = self.root / "run.sh"
        text = self.report("allow_remote_control yes\nlisten_on x\n" + self.block(), command=str(run),
                           on_path=False, env={"SHELL": "/bin/zsh"})
        self.assertNotIn("PATH", text)
        self.assertIn(f"    {run} --dry-run", text)
        self.assertIn(f"Run `{run} --setup` any time", text)

    def test_the_command_is_the_installer_wrapper_for_this_folder_only(self):
        def wrapper(folder, target):
            folder.mkdir(parents=True)
            (folder / "kitty-kater").write_text(f"#!/bin/sh\n{WRAPPER_MARKER}\nexec '{target}/run.sh' \"$@\"\n")
            return str(folder / "kitty-kater")
        run, other, bin_folder = str(self.root / "run.sh"), self.folder / "other", self.folder / ".local/bin"
        wrapper(other, self.folder / "elsewhere")
        env = {"PATH": str(other), "HOME": str(self.folder)}
        self.assertEqual(own_command(self.root, env), run)
        mine = wrapper(bin_folder, self.root)
        self.assertEqual(own_command(self.root, env), mine)
        self.assertEqual(own_command(self.root, {**env, "PATH": str(bin_folder)}), mine)
        self.assertEqual(own_command(self.root, {**env, "KTM_INSTALL_BIN": str(other)}), run)

    def test_linux_uses_super_and_has_no_clipboard_shortcut(self):
        block = self.block(mac=False)
        self.assertIn("map ctrl+alt+super+e kitten", block)
        self.assertNotIn("copy_clipboard_to_agent", block)
        self.assertEqual((block.splitlines()[0], block.splitlines()[-1]), (BEGIN, END))


@unittest.skipUnless(shutil.which("git"), "git is required")
class InstallerTests(unittest.TestCase):
    """Pipes install.sh into sh, as `curl -fsSL https://kater.sh/kitty/install.sh | sh` does."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.home = self.folder / "home"
        self.home.mkdir()
        self.source = self.folder / "source"
        files = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-co", "--exclude-standard", "-z"],
                               check=True, capture_output=True, text=True).stdout.split("\0")
        for name in filter(None, files):
            if (ROOT / name).is_file():
                (self.source / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(ROOT / name), str(self.source / name))
        git(self.source, "init", "-q", "-b", "main")
        self.commit("first")
        self.app = self.home / ".kitty-kater"

    def commit(self, message):
        git(self.source, "add", "-A")
        git(self.source, "commit", "-qm", message)

    def install(self, shell="sh", **env):
        environment = {"HOME": str(self.home), "PATH": os.environ["PATH"], "SHELL": "/bin/zsh",
                       "KITTY_CONFIG_DIRECTORY": str(self.home / ".config/kitty"),
                       "KTM_INSTALL_REPO": str(self.source), **env}
        result = subprocess.run([shell], input=INSTALLER, env=environment, capture_output=True, text=True,
                                timeout=120)
        return result.returncode, result.stdout + result.stderr

    def test_installs_then_upgrades_and_keeps_local_settings(self):
        code, text = self.install()
        self.assertEqual(code, 0, text)
        self.assertIn("Installed kitty-kater in ~/.kitty-kater.", text)
        self.assertIn("kitty-kater main (", text)
        command = self.home / ".local/bin/kitty-kater"
        self.assertTrue(os.access(str(command), os.X_OK))
        setup = subprocess.run([str(command), "--setup"], capture_output=True, text=True, timeout=60,
                               env={"HOME": str(self.home), "PATH": os.environ["PATH"]})
        self.assertIn("Run `kitty-kater --setup` any time to see this again.", setup.stdout, setup.stderr)
        self.assertIn('export PATH="$HOME/.local/bin:$PATH"', setup.stdout)

        (self.app / ".env").write_text("KTM_API_KEY=mine\n")
        config = (self.app / "config.json").read_text()
        (self.app / "config.json").write_text(config.replace('"poll_interval": ', '"poll_interval":  '))
        (self.source / "README.md").write_text("new readme\n")
        self.commit("second")
        code, text = self.install()
        self.assertEqual(code, 0, text)
        self.assertIn("Upgraded kitty-kater in ~/.kitty-kater.", text)
        self.assertEqual((self.app / "README.md").read_text(), "new readme\n")
        self.assertEqual((self.app / ".env").read_text(), "KTM_API_KEY=mine\n")
        self.assertIn('"poll_interval":  ', (self.app / "config.json").read_text())
        self.assertNotIn("Set your model key", text)

        code, text = self.install()
        self.assertIn("kitty-kater is already up to date in ~/.kitty-kater.", text)

    def test_a_conflicting_local_change_is_set_aside(self):
        self.assertEqual(self.install()[0], 0)
        path = "config.json"
        original = (self.source / path).read_text()
        (self.app / path).write_text(original.replace('"poll_interval": ', '"poll_interval": 9, "x": '))
        (self.source / path).write_text(original.replace('"poll_interval": ', '"poll_interval": 7, "y": '))
        self.commit("conflict")
        code, text = self.install()
        self.assertEqual(code, 0, text)
        self.assertIn("so they were set aside:\n    config.json", text)
        self.assertEqual((self.app / path).read_text(), (self.source / path).read_text())
        self.assertEqual(len(git(self.app, "stash", "list").splitlines()), 1)

    def test_installs_the_newest_release_with_this_installer(self):
        git(self.source, "tag", "v0.6.1")
        self.assertIn("kitty-kater main (", self.install()[1])
        shutil.rmtree(str(self.app))
        for tag in ("v0.7.0", "v0.9.0", "v0.10.0"):
            git(self.source, "tag", tag)
        self.assertIn("kitty-kater v0.10.0 is installed", self.install()[1])
        self.assertIn("kitty-kater v0.9.0 is installed", self.install(KTM_INSTALL_VERSION="v0.9.0")[1])

    def test_moves_old_data_and_leaves_a_foreign_command_alone(self):
        old = self.home / ".local/share/kitty-tab-monitor"
        old.mkdir(parents=True)
        (old / "monitor.log").write_text("log\n")
        command = self.home / ".local/bin/kitty-kater"
        command.parent.mkdir(parents=True)
        command.write_text("#!/bin/sh\necho mine\n")
        code, text = self.install()
        self.assertEqual(code, 0, text)
        self.assertEqual((self.home / ".local/share/kitty-kater/monitor.log").read_text(), "log\n")
        self.assertFalse(old.exists())
        self.assertEqual(command.read_text(), "#!/bin/sh\necho mine\n")
        self.assertIn("Left ~/.local/bin/kitty-kater alone", text)
        self.assertIn("~/.kitty-kater/run.sh --dry-run", text)

    def test_never_takes_over_a_folder_it_did_not_make(self):
        self.app.mkdir()
        code, text = self.install()
        self.assertEqual(code, 1)
        self.assertIn("exists but is not a kitty-kater checkout", text)
        shutil.rmtree(str(self.app))
        git(self.folder, "clone", "-q", str(self.source), str(self.app))
        code, text = self.install()
        self.assertEqual(code, 1)
        self.assertIn("is a git checkout on branch main", text)
        self.assertFalse(list(self.home.glob(".kitty-kater.installing.*")))

    def test_a_failed_first_install_leaves_nothing_behind(self):
        code, text = self.install(KTM_INSTALL_VERSION="v9.9.9")
        self.assertEqual(code, 1)
        self.assertIn("no version or branch named v9.9.9", text)
        # Apple's python3 may add its own ~/Library/Caches; the installer leaves nothing of its own.
        self.assertEqual([path.name for path in self.home.iterdir() if path.name != "Library"], [])

    @unittest.skipUnless(shutil.which("dash"), "dash is not installed")
    def test_runs_under_dash_as_on_debian_and_ubuntu(self):
        code, text = self.install(shell="dash")
        self.assertEqual(code, 0, text)
        self.assertIn("Installed kitty-kater in ~/.kitty-kater.", text)


if __name__ == "__main__":
    unittest.main()
