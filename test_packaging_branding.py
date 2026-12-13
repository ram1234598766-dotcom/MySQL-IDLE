"""Packaging/UI resource contracts for the shared product logo."""
from pathlib import Path
import unittest
from PIL import Image

ROOT = Path(__file__).resolve().parent


class PackagingBrandingTests(unittest.TestCase):
    def test_beginner_only_experience_keeps_advanced_features_available(self):
        desktop = (ROOT / "mysql_idle.py").read_text(encoding="utf-8")
        workspace = (ROOT / "sql_workspace.py").read_text(encoding="utf-8")

        self.assertIn('text="BEGINNER WORKSPACE"', desktop)
        self.assertIn('self.beginner_guide_frame.pack(side=tk.TOP, fill=tk.X)', desktop)
        self.assertIn('"1  Connect to MySQL"', desktop)
        self.assertIn('"2  Choose database"', desktop)
        self.assertIn('"3  Explore tables"', desktop)
        self.assertIn('"4  Try a safe query"', desktop)
        self.assertIn("def show_beginner_guide(self):", desktop)
        self.assertIn("def insert_beginner_query(self):", desktop)
        self.assertIn("Advanced tools and security controls remain available from the menus.", desktop)
        self.assertNotIn("experience_m = tk.Menu", desktop)
        self.assertNotIn('bar.add_cascade(label="Experience"', desktop)
        self.assertNotIn("developer_toolbar", desktop)
        self.assertNotIn("Developer experience", desktop)
        # Legacy configuration is actively scrubbed; no layout selector or mode branch remains.
        self.assertIn('data.pop("experience_mode", None)', desktop)
        self.assertIn('safe_cfg.pop("experience_mode", None)', desktop)
        self.assertNotIn("experience_mode", workspace)
        self.assertIn("Beginner tip: start with SELECT to read data.", workspace)
        self.assertIn("beginner_tip.pack(fill=tk.X, pady=(0, 8))", workspace)

    def test_both_windows_executables_embed_the_generated_product_icon(self):
        for filename in ("mysql_idle.spec", "mysql_idle_portable.spec"):
            with self.subTest(filename=filename):
                source = (ROOT / filename).read_text(encoding="utf-8")
                self.assertIn("assets/mysqlidle.ico", source)
                self.assertIn("icon='assets/mysqlidle.ico'", source)

        generator = (ROOT / "tools" / "generate_brand_assets.py").read_text(encoding="utf-8")
        self.assertIn('LOGO_SOURCE = ASSETS / "mysqlidle-logo.png"', generator)
        self.assertTrue((ROOT / "assets" / "mysqlidle-logo.png").is_file())

    def test_windows_ico_sizes_are_direct_nearest_neighbor_resizes_of_the_original(self):
        source_path = ROOT / "assets" / "mysqlidle-logo.png"
        icon_path = ROOT / "assets" / "mysqlidle.ico"
        sizes = {(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (96, 96), (128, 128), (256, 256)}
        with Image.open(source_path) as source_image:
            source = source_image.convert("RGBA")
        with Image.open(icon_path) as icon:
            self.assertEqual(icon.ico.sizes(), sizes)
            for size in sorted(sizes):
                with self.subTest(size=size):
                    actual = icon.ico.getimage(size).convert("RGBA")
                    expected = source.resize(size, Image.Resampling.NEAREST)
                    self.assertEqual(list(actual.getdata()), list(expected.getdata()),
                                     "Every Windows ICO frame must come directly from the original logo without blur.")

    def test_windows_mysql_connection_defaults_to_certificate_optional_tls(self):
        source = (ROOT / "mysql_idle.py").read_text(encoding="utf-8")
        self.assertIn("DEFAULT_MYSQL_TLS_VERIFY = False", source)
        self.assertIn('defaults.get("tls_verify", DEFAULT_MYSQL_TLS_VERIFY)', source)
        self.assertIn('params.get("tls_verify", DEFAULT_MYSQL_TLS_VERIFY)', source)
        self.assertIn("tls_verify=DEFAULT_MYSQL_TLS_VERIFY", source)
        requirements = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("PyMySQL>=1.2.4,<2.0", requirements)

    def test_installer_is_branded_and_uses_native_uninstall_flow(self):
        source = (ROOT / "MySQLIDLE.iss").read_text(encoding="utf-8")
        for expected in (
            "SetupIconFile=",
            "WizardImageFile=",
            "WizardSmallImageFile=",
            "UninstallDisplayIcon=",
            "[Files]",
            "recursesubdirs createallsubdirs",
            "[Icons]",
            "[Run]",
            "WizardStyle=modern dynamic includetitlebar",
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, source)
        # Keep uninstallation on Inno Setup's native path. Custom Pascal callbacks
        # caused a user-reported "Could not call proc" runtime error in uninstall.
        for unsafe_callback in (
            "[Code]",
            "InitializeUninstall",
            "InitializeUninstallProgressForm",
            "CurUninstallStepChanged",
            "UninstallSilent",
            "DelTree(",
            "npbstMarquee",
        ):
            with self.subTest(unsafe_callback=unsafe_callback):
                self.assertNotIn(unsafe_callback, source)
        self.assertNotIn('[UninstallDelete]\\nType: filesandordirs; Name: "{app}"', source)
        self.assertNotIn("WizardSilent", source)

    def test_setup_wizard_artwork_uses_the_same_logo_without_redesign(self):
        generator = (ROOT / "tools" / "generate_brand_assets.py").read_text(encoding="utf-8")
        installer = (ROOT / "MySQLIDLE.iss").read_text(encoding="utf-8")
        self.assertIn('LOGO_SOURCE = ASSETS / "mysqlidle-logo.png"', generator)
        self.assertIn("SetupIconFile=assets\\mysqlidle.ico", installer)
        self.assertIn("WizardImageFile=assets\\wizard-image.bmp", installer)
        self.assertIn("WizardSmallImageFile=assets\\wizard-small.bmp", installer)
        self.assertNotIn("_centered_text", generator)
        self.assertNotIn("SQL WORKSPACE", generator)
        self.assertNotIn("QUERY", generator)
        self.assertNotIn("BROWSE", generator)
        self.assertNotIn("EXPORT", generator)

        source_path = ROOT / "assets" / "mysqlidle-logo.png"
        with Image.open(source_path) as source_image:
            source = source_image.convert("RGBA")

        # The installer side panel contains the original source pixels at native 96x96 size.
        with Image.open(ROOT / "assets" / "wizard-image.bmp") as actual_panel:
            self.assertEqual(actual_panel.size, (164, 314))
            mark = source.copy()
            expected_panel = Image.new("RGB", (164, 314), (11, 24, 42))
            expected_panel.paste(mark, ((164 - mark.width) // 2, (314 - mark.height) // 2), mark)
            self.assertEqual(list(actual_panel.convert("RGB").getdata()), list(expected_panel.getdata()),
                             "Installer wizard must show the same logo, not a separate redesign.")

        # The small wizard badge must also be just the same fitted source image.
        with Image.open(ROOT / "assets" / "wizard-small.bmp") as actual_small:
            self.assertEqual(actual_small.size, (55, 55))
            mark = source.resize((55, 55), Image.Resampling.NEAREST)
            expected_small = Image.new("RGB", (55, 55), (11, 24, 42))
            expected_small.paste(mark, (0, 0), mark)
            self.assertEqual(list(actual_small.convert("RGB").getdata()), list(expected_small.getdata()),
                             "Small wizard image must use the same source artwork.")

    def test_main_workspace_renders_the_original_logo_with_refined_desktop_chrome(self):
        desktop = (ROOT / "mysql_idle.py").read_text(encoding="utf-8")
        generator = (ROOT / "tools" / "generate_brand_assets.py").read_text(encoding="utf-8")
        source = (ROOT / "assets" / "mysqlidle-logo.png").read_bytes()

        self.assertIn("self.brand_header = header", desktop)
        self.assertIn("window.iconbitmap(default=str(icon_path))", desktop)
        self.assertIn("if not icon_set and logo_path.is_file()", desktop)
        self.assertIn("_apply_window_icon(self)", desktop)
        # Validate the current premium workbench chrome rather than the retired flat toolbar.
        self.assertIn('header = tk.Frame(self.root, bg=colors["header"], padx=18, pady=10)', desktop)
        self.assertIn('text="MySQL  /  MariaDB workbench"', desktop)
        self.assertIn('text="DESKTOP EDITION"', desktop)
        self.assertIn('self.connection_state_var = tk.StringVar(value="OFFLINE")', desktop)
        self.assertIn('text="SQL CONSOLE"', desktop)
        self.assertIn('tk.Frame(self.root, bg=colors["border"], height=1', desktop)
        self.assertIn('text="START HERE"', desktop)
        self.assertIn('text="A guided workspace for learning SQL"', desktop)
        self.assertIn('"1  Connect to MySQL"', desktop)
        self.assertIn('"2  Choose database"', desktop)
        self.assertIn('"3  Explore tables"', desktop)
        self.assertIn('"4  Try a safe query"', desktop)
        self.assertNotIn("developer_toolbar", desktop)
        self.assertIn('_toolbar_button_colors(primary=primary, hovered=False)', desktop)
        self.assertIn('self.brand_logo_source = tk.PhotoImage(file=str(logo_path))', desktop)
        self.assertIn("self.brand_logo_image = self.brand_logo_source", desktop)
        self.assertIn('text="MySQL IDLE"', desktop)
        self.assertIn('root.geometry("1180x800")', desktop)
        self.assertIn('root.minsize(840, 560)', desktop)
        self.assertIn("def _configure_ttk_style(root)", desktop)
        self.assertIn('style.configure("TButton", padding=(12, 7)', desktop)
        self.assertIn("icon_set = False", desktop)
        self.assertIn("if not icon_set and logo_path.is_file()", desktop)
        self.assertIn("self.logo_image = self.logo_source_image", desktop)
        self.assertNotIn(".subsample(", desktop)

        # Main workspace and connection page resolve the same unmodified PNG source.
        with Image.open(ROOT / "assets" / "mysqlidle-logo.png") as image:
            self.assertEqual(image.size, (96, 96))
            self.assertEqual(image.format, "PNG")
        self.assertGreater(len(source), 0)
        self.assertIn('LOGO_SOURCE = ASSETS / "mysqlidle-logo.png"', generator)
        self.assertIn("Use the generated multi-size ICO where supported, avoiding DPI-induced blur.", desktop)

    def test_compact_connect_dialog_confirms_password_below_and_hides_advanced_tls(self):
        desktop = (ROOT / "mysql_idle.py").read_text(encoding="utf-8")
        create_password = desktop.index("self.master_password_entry.grid(row=0, column=1")
        confirm_label = desktop.index('tk.Label(access, text="Confirm master password"')
        confirm_entry = desktop.index("self.master_password_confirm_entry.grid(row=1, column=1")
        helper_text = desktop.index("Use at least {MIN_MASTER_PASSWORD_LENGTH}")
        self.assertLess(create_password, confirm_label)
        self.assertLess(confirm_label, confirm_entry)
        self.assertLess(confirm_entry, helper_text)
        self.assertIn("confirmation = self.master_password_confirm_var.get()", desktop)
        self.assertIn("if master_password != confirmation:", desktop)

        self.assertNotIn('("MySQL CA certificate (optional)", "ssl_ca", False)', desktop)
        self.assertIn('self.vars["ssl_ca"] = tk.StringVar(value=str(defaults.get("ssl_ca", "")))', desktop)
        self.assertIn("def _toggle_advanced_tls(self):", desktop)
        self.assertIn("self.advanced_tls_frame.grid_remove()", desktop)
        self.assertIn('text="Connect to MySQL"', desktop)

    def test_first_run_keeps_sql_workspace_hidden_until_database_connection_succeeds(self):
        desktop = (ROOT / "mysql_idle.py").read_text(encoding="utf-8")
        flow_start = desktop.index("    def _handle_startup_connection_failure(self):")
        flow_end = desktop.index("    def startup_authenticate(self):", flow_start)
        failure_flow = desktop[flow_start:flow_end]
        connect_start = desktop.index("    def connect_dialog(", flow_end)
        connect_end = desktop.index("    def disconnect(self):", connect_start)
        connect_flow = desktop[connect_start:connect_end]
        poll_start = desktop.index("    def _poll_worker_events(self):")
        connect_state = desktop.index('                elif kind == "connection_state":', poll_start)
        poll_end = desktop.index("    # ------------------------------------------------------------ connection --", connect_state)
        poll = desktop[poll_start:poll_end]

        self.assertIn("root.withdraw()", desktop[desktop.index("def main():"):])
        self.assertIn("if connected and self._startup_reveal_pending:", poll)
        self.assertIn("self.root.deiconify()", poll)
        self.assertIn("self._pending_startup_connect_error = message", poll)
        self.assertIn("self.root.after_idle(self._handle_startup_connection_failure)", poll)
        retry_dialog_start = desktop.index("    def _open_startup_retry_connection_dialog(")
        retry_dialog_end = desktop.index("    def _handle_startup_connection_failure(", retry_dialog_start)
        retry_dialog = desktop[retry_dialog_start:retry_dialog_end]
        self.assertIn(
            "self._open_startup_retry_connection_dialog(defaults)",
            failure_flow,
        )
        self.assertIn("self.connect_dialog(defaults_override=defaults)", retry_dialog)
        self.assertIn("self._startup_reveal_pending = True", connect_flow)
        self.assertNotIn("self.root.deiconify()", failure_flow + connect_flow)
        self.assertIn("if initial_page or shell_was_hidden:", connect_flow)
        self.assertIn("require_master_password=initial_page", connect_flow)

    def test_returning_user_uses_master_only_unlock_and_encrypted_auto_connect(self):
        desktop = (ROOT / "mysql_idle.py").read_text(encoding="utf-8")
        unlock_start = desktop.index("class MasterPasswordDialog")
        unlock_end = desktop.index("# Serialized database worker", unlock_start)
        unlock_dialog = desktop[unlock_start:unlock_end]
        auth_start = desktop.index("    def startup_authenticate(self):")
        auth_end = desktop.index("    def connect_dialog(", auth_start)
        startup = desktop[auth_start:auth_end]
        main = desktop[desktop.index("def main():"):]

        self.assertIn("load_password_record(MASTER_PASSWORD_PATH)", startup)
        self.assertIn("MasterPasswordDialog(", startup)
        self.assertIn("require_mysql_password=not MYSQL_CREDENTIALS_PATH.is_file()", startup)
        self.assertIn("load_encrypted_mysql_credentials(", startup)
        self.assertIn("self.connect(**credentials)", startup)
        self.assertIn("create_mysql_credentials_key(master_password)", startup)
        self.assertIn("self.startup_connect_pending = False", startup)
        self.assertIn("self.mysql_password_required", unlock_dialog)
        self.assertIn('text="MySQL account password"', unlock_dialog)
        self.assertIn("if self.mysql_password_required:", unlock_dialog)
        self.assertIn("self.mysql_password = (", unlock_dialog)
        self.assertIn("encrypted_credentials = encrypt_mysql_credentials_with_key(", startup)
        self.assertIn("self.connect(**credentials, encrypted_credentials=encrypted_credentials)", startup)
        self.assertNotIn('"host"', unlock_dialog)
        self.assertNotIn('"user"', unlock_dialog)
        self.assertNotIn('"database"', unlock_dialog)
        self.assertNotIn("self.FIELDS", unlock_dialog)
        self.assertIn("verify_password(candidate, self.password_record)", unlock_dialog)
        self.assertIn("backup_password_record(MASTER_PASSWORD_PATH)", unlock_dialog)
        self.assertIn("backup_encrypted_mysql_credentials(MYSQL_CREDENTIALS_PATH)", unlock_dialog)
        self.assertIn("self.master_password = candidate", unlock_dialog)
        self.assertIn("root.after_idle(lambda: _run_startup_authentication(app, root))", main)
        self.assertNotIn("root.after_idle(app.connect_dialog)", main)

    def test_credential_vault_is_persisted_only_after_successful_mysql_login(self):
        desktop = (ROOT / "mysql_idle.py").read_text(encoding="utf-8")
        worker_start = desktop.index("    def _connect(self, params):")
        worker_end = desktop.index("    def _close_connection(", worker_start)
        worker_connect = desktop[worker_start:worker_end]
        poll_start = desktop.index("    def _poll_worker_events(self):")
        poll_end = desktop.index("    # ------------------------------------------------------------ connection --", poll_start)
        poll = desktop[poll_start:poll_end]

        self.assertIn('self.emit("connect_success", params.get("encrypted_credentials"))', worker_connect)
        self.assertIn('elif kind == "connect_success":', poll)
        self.assertIn("encrypted_record = event[1] if len(event) > 1 else None", poll)
        self.assertIn("save_encrypted_mysql_credentials(", poll)
        self.assertIn('"encrypted_credentials": encrypted_credentials,', desktop)
        state_start = poll.index('elif kind == "connection_state":')
        state_end = poll.index('elif kind == "task_done":', state_start)
        self.assertNotIn("save_encrypted_mysql_credentials(", poll[state_start:state_end])

    def test_windows_startup_requires_master_password_and_android_uses_same_verifier(self):
        desktop = (ROOT / "mysql_idle.py").read_text(encoding="utf-8")
        companion = (ROOT / "mobile_companion.py").read_text(encoding="utf-8")
        self.assertIn('MASTER_PASSWORD_PATH = APP_DATA_DIR / "master_password.json"', desktop)
        self.assertNotIn("_authenticate_startup", desktop)
        self.assertIn("require_master_password=initial_page", desktop)
        self.assertIn("class MasterPasswordDialog", desktop)
        self.assertIn("self.password_record = load_password_record(MASTER_PASSWORD_PATH)", desktop)
        self.assertIn("verify_password(master_password, self.password_record)", desktop)
        self.assertIn("Create master password", desktop)
        self.assertIn("MySQL account password", desktop)
        self.assertIn("self.logo_image = self.logo_source_image", desktop)
        self.assertNotIn(".subsample(", desktop)
        self.assertIn("root.after_idle(lambda: _run_startup_authentication(app, root))", desktop)
        self.assertNotIn("root.after_idle(app.connect_dialog)", desktop)
        self.assertNotIn("root.after(250, self.connect_dialog)", desktop)
        self.assertIn("self.startup_connect_pending = False", desktop)
        self.assertIn("password_record=password_record", desktop)
        self.assertIn("from password_auth import is_password_record, verify_password", companion)
        self.assertIn('master_password = data.get("masterPassword", "")', companion)
        self.assertIn("password_valid = verify_password(master_password, owner.password_record)", companion)
        self.assertIn("Invalid master password or pairing code.", companion)

    def test_installer_creates_desktop_shortcut_with_explicit_shared_icon(self):
        source = (ROOT / "MySQLIDLE.iss").read_text(encoding="utf-8")
        self.assertIn("WizardStyle=modern dynamic includetitlebar", source)
        self.assertIn('UninstallDisplayIcon={app}\\_internal\\assets\\mysqlidle.ico', source)
        self.assertIn('Name: "{autodesktop}\\MySQL IDLE"', source)
        self.assertIn('IconFilename: "{app}\\_internal\\assets\\mysqlidle.ico"; IconIndex: 0', source)
        self.assertNotIn("Tasks: desktopicon", source)

    def test_readme_logo_is_the_exact_shared_source_for_android_and_windows(self):
        source_path = ROOT / "assets" / "mysqlidle-logo.png"
        android_logo = ROOT / "android-app/app/src/main/res/drawable-nodpi/ic_mysqlidle_logo.png"
        self.assertTrue(source_path.is_file())
        self.assertTrue(android_logo.is_file())
        self.assertTrue((ROOT / "tools" / "sync_logo_resources.py").is_file())
        self.assertFalse((ROOT / "tools" / "generate_play_store_assets.py").exists())

        with Image.open(source_path) as source_image:
            self.assertEqual(source_image.format, "PNG")
            self.assertEqual(source_image.size, (96, 96))
        self.assertEqual(
            android_logo.read_bytes(),
            source_path.read_bytes(),
            "Android must embed the exact original PNG bytes, without resizing or editing.",
        )

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("![MySQL IDLE logo](assets/mysqlidle-logo.png)", readme)
        generator = (ROOT / "tools" / "generate_brand_assets.py").read_text(encoding="utf-8")
        self.assertIn('LOGO_SOURCE = ASSETS / "mysqlidle-logo.png"', generator)
        self.assertNotIn("mysqlidle-logo-reference.webp", generator)
        workflow = (ROOT / ".github" / "workflows" / "build-exe-apk.yml").read_text(encoding="utf-8")
        self.assertIn("python tools/sync_logo_resources.py", workflow)
        self.assertNotIn("generate_play_store_assets.py", workflow)
        self.assertNotIn("MySQLIDLE-Play-Store-Assets.zip", workflow)

    def test_android_launcher_and_splash_use_the_supplied_logo(self):
        manifest = (ROOT / "android-app/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
        self.assertIn('android:icon="@mipmap/ic_launcher"', manifest)
        self.assertIn('android:roundIcon="@mipmap/ic_launcher_round"', manifest)
        self.assertIn('android:name=".MainActivity"', manifest)
        self.assertIn('android:name="android.intent.action.MAIN"', manifest)
        self.assertIn('android:name="android.intent.category.LAUNCHER"', manifest)

        for filename in ("ic_launcher.xml", "ic_launcher_round.xml"):
            legacy = ROOT / "android-app/app/src/main/res/mipmap-anydpi" / filename
            adaptive = ROOT / "android-app/app/src/main/res/mipmap-anydpi-v26" / filename
            with self.subTest(resource=str(legacy)):
                self.assertIn("@drawable/ic_mysqlidle_logo", legacy.read_text(encoding="utf-8"))
            with self.subTest(resource=str(adaptive)):
                self.assertIn("@drawable/ic_launcher_foreground", adaptive.read_text(encoding="utf-8"))

        foreground = (ROOT / "android-app/app/src/main/res/drawable/ic_launcher_foreground.xml").read_text(encoding="utf-8")
        self.assertIn("@drawable/ic_mysqlidle_logo", foreground)
        main_activity = (ROOT / "android-app/app/src/main/java/com/mysqlidle/mobile/MainActivity.kt").read_text(encoding="utf-8")
        self.assertIn("R.drawable.ic_mysqlidle_logo", main_activity)
        self.assertIn('contentDescription = "MySQL IDLE logo"', main_activity)
        self.assertIn('label("MySQL IDLE", 27f)', main_activity)
        self.assertIn('MySQL IDLE master password', main_activity)
        self.assertIn('https://github.com/ram1234598766-dotcom/MySQL-IDLE/blob/main/PRIVACY_POLICY.md', main_activity)
        android_strings = (ROOT / "android-app" / "app" / "src" / "main" / "res" / "values" / "strings.xml").read_text(encoding="utf-8")
        self.assertIn('<string name="app_name">MySQL IDLE</string>', android_strings)
        styles = (ROOT / "android-app/app/src/main/res/values/styles.xml").read_text(encoding="utf-8")
        self.assertIn("@drawable/ic_launcher_foreground", styles)


    def test_android_api_36_configuration_and_edge_to_edge_insets(self):
        app_build = (ROOT / "android-app/app/build.gradle.kts").read_text(encoding="utf-8")
        root_build = (ROOT / "android-app/build.gradle.kts").read_text(encoding="utf-8")
        activity = (ROOT / "android-app/app/src/main/java/com/mysqlidle/mobile/MainActivity.kt").read_text(encoding="utf-8")
        workflow = (ROOT / ".github/workflows/build-exe-apk.yml").read_text(encoding="utf-8")
        self.assertIn("compileSdk = 36", app_build)
        self.assertIn("targetSdk = 36", app_build)
        self.assertRegex(root_build, r'id\("com\.android\.application"\) version "\d+\.\d+\.\d+" apply false')
        self.assertIn("gradle-version: \"9.8.1\"", workflow)
        self.assertIn("group: mysqlidle-${{ github.workflow }}-${{ github.ref }}", workflow)
        self.assertIn("cancel-in-progress: ${{ github.event_name == 'pull_request' }}", workflow)
        self.assertIn('build-tools;36.0.0', workflow)
        self.assertIn("APK must target Android API level 36 or higher.", workflow)
        self.assertIn("winget install 9NQ7512CXL7T", workflow)
        self.assertIn('exec -3.15 -c "import sys; print(sys.executable)"', workflow)
        self.assertIn("MYSQLIDLE_PYTHON=$pythonExecutable", workflow)
        self.assertIn('shell: pwsh', workflow)
        self.assertIn('Start-Process -FilePath $env:MYSQLIDLE_PYTHON -ArgumentList $testArgs -Wait -PassThru -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath', workflow)
        self.assertIn('if ($testProcess.ExitCode -ne 0)', workflow)
        self.assertIn('All regression tests passed (exit code 0).', workflow)
        self.assertIn('exit 0', workflow)
        self.assertNotIn("MYSQLIDLE_PYMANAGER exec -3.15 .\\run_ci_tests.py", workflow)
        self.assertIn("bash tools/setup_python_3_15_linux.sh", workflow)
        linux_setup = (ROOT / "tools/setup_python_3_15_linux.sh").read_text(encoding="utf-8")
        self.assertIn('version="3.15.0"', linux_setup)
        self.assertIn('archive="${RUNNER_TEMP:?}/Python-${version}.tar.xz"', linux_setup)
        self.assertIn("ba4bed1ba346b916890b76d9e320451420aa69f6408997d33c66482eeae3d575", linux_setup)
        self.assertIn("python3.15", linux_setup)
        self.assertNotIn('python-version: "3.14.8"', workflow)
        windows_builder = (ROOT / "build_windows.ps1").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("py -3.15", windows_builder)
        self.assertIn("pyinstaller==6.22.3 pillow==12.3.0", windows_builder)
        self.assertIn("Python 3.15", readme)
        self.assertIn("WindowInsets.Type.systemBars()", activity)
        self.assertIn("applySystemBarInsets(scroll)", activity)
        self.assertIn("applySystemBarInsets(page)", activity)
        self.assertIn("Privacy Policy", activity)
        self.assertIn("https://github.com/ram1234598766-dotcom/MySQL-IDLE/blob/main/PRIVACY_POLICY.md", activity)
        privacy = (ROOT / "PRIVACY_POLICY.md").read_text(encoding="utf-8")
        self.assertIn("# Privacy Policy — MySQL IDLE Mobile", privacy)
        self.assertIn("contact", privacy.lower())



    def test_shared_sql_formatter_is_wired_into_both_clients_and_bundles(self):
        formatter = (ROOT / "sql_formatter.py").read_text(encoding="utf-8")
        desktop = (ROOT / "mysql_idle.py").read_text(encoding="utf-8")
        companion = (ROOT / "mobile_companion.py").read_text(encoding="utf-8")
        metadata = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("def format_sql(sql: str)", formatter)
        self.assertIn("from sql_formatter import format_sql", desktop)
        self.assertIn("from sql_formatter import format_sql", companion)
        self.assertIn("Format SQL Input", desktop)
        self.assertIn("<Control-Shift-f>", desktop)
        self.assertIn('id="formatBtn"', companion)
        self.assertIn('"/api/format"', companion)
        self.assertIn('"sql_formatter"', metadata)
        for filename in ("mysql_idle.spec", "mysql_idle_portable.spec"):
            spec = (ROOT / filename).read_text(encoding="utf-8")
            self.assertIn("'sql_formatter'", spec)

    def test_query_intelligence_is_packaged_and_connected_to_both_clients(self):
        for filename in ("mysql_idle.spec", "mysql_idle_portable.spec"):
            source = (ROOT / filename).read_text(encoding="utf-8")
            self.assertIn("'query_intelligence'", source)
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('"query_intelligence"', pyproject)
        desktop = (ROOT / "mysql_idle.py").read_text(encoding="utf-8")
        mobile = (ROOT / "mobile_companion.py").read_text(encoding="utf-8")
        self.assertIn("def explain_current_query", desktop)
        self.assertIn("def show_schema_explorer", desktop)
        self.assertIn('path == "/api/explain"', mobile)
        self.assertIn('path == "/api/schema"', mobile)


    def test_sql_workspace_is_included_in_desktop_distribution(self):
        desktop = (ROOT / "mysql_idle.py").read_text(encoding="utf-8")
        metadata = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        module = (ROOT / "sql_workspace.py").read_text(encoding="utf-8")
        self.assertIn("from sql_workspace import SQLWorkspaceWindow", desktop)
        self.assertIn("def show_sql_workspace(self):", desktop)
        self.assertIn("def run_workspace_sql(self,", desktop)
        self.assertIn("Ctrl+Shift+N", desktop)
        self.assertIn("Saved connection profiles", desktop)
        self.assertIn("def _save_connection_profile(self):", desktop)
        self.assertIn("self._preflight_statements(", desktop)
        self.assertIn("not workspace.close_window()", desktop)
        self.assertIn("return False", module)
        self.assertIn("MAX_SQL_BOOKMARKS = 25", module)
        self.assertIn("def sanitize_sql_bookmarks(value):", module)
        self.assertIn('"sql_workspace"', metadata)
        for filename in ("mysql_idle.spec", "mysql_idle_portable.spec"):
            spec = (ROOT / filename).read_text(encoding="utf-8")
            self.assertIn("'sql_workspace'", spec)

    def test_database_backup_and_schema_tools_are_packaged_and_guarded(self):
        desktop = (ROOT / "mysql_idle.py").read_text(encoding="utf-8")
        backup = (ROOT / "database_backup.py").read_text(encoding="utf-8")
        tools = (ROOT / "database_tools.py").read_text(encoding="utf-8")
        metadata = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

        self.assertIn("from database_backup import write_database_backup", desktop)
        self.assertIn("def backup_current_database(self):", desktop)
        self.assertIn("def compare_schema_with_database(self):", desktop)
        self.assertIn("def show_schema_compare_report(self, report):", desktop)
        self.assertIn('elif kind == "backup":', desktop)
        self.assertIn('elif kind == "schema_compare":', desktop)
        self.assertIn("data_cursor_class=pymysql.cursors.SSCursor", desktop)
        self.assertIn("MAX_BACKUP_BYTES = 2 * 1024 * 1024 * 1024", backup)
        self.assertIn("os.replace(temporary, target)", backup)
        self.assertIn("def build_schema_comparison(", tools)
        self.assertIn("def render_add_column_definition(", tools)
        self.assertIn("No DROP TABLE, DROP COLUMN or MODIFY COLUMN statements are generated.", tools)
        self.assertIn('"database_backup"', metadata)
        self.assertIn('"database_tools"', metadata)
        for filename in ("mysql_idle.spec", "mysql_idle_portable.spec"):
            spec = (ROOT / filename).read_text(encoding="utf-8")
            self.assertIn("'database_backup'", spec)
            self.assertIn("'database_tools'", spec)

    def test_release_version_metadata_is_consistent(self):
        desktop = (ROOT / "mysql_idle.py").read_text(encoding="utf-8")
        metadata = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        installer = (ROOT / "MySQLIDLE.iss").read_text(encoding="utf-8")
        android = (ROOT / "android-app" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
        workflow = (ROOT / ".github" / "workflows" / "build-exe-apk.yml").read_text(encoding="utf-8")
        self.assertIn('APP_VERSION = "3.5"', desktop)
        self.assertIn('version = "3.5.0"', metadata)
        self.assertIn('# MySQL IDLE 3.5', readme)
        self.assertIn('MySQL IDLE 3.5 Build N', readme)
        self.assertIn('#define MyAppVersion "3.5.0"', installer)
        self.assertIn('versionName = ciBuildNumber?.let { "3.5.0+$it" } ?: "3.5.0"', android)
        self.assertIn("v3.5.0-build.{0}", workflow)
        self.assertIn("MySQL IDLE 3.5 Build", workflow)


if __name__ == "__main__":
    unittest.main(verbosity=2)
