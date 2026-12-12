# PyInstaller spec for a stable, fast-starting one-folder desktop build.
# Build with: pyinstaller --clean mysql_idle.spec
# Output: dist/mysql_idle/mysql_idle.exe on Windows.
#
# Changes for professionalism:
# - Added systematic excludes for stdlib packages not needed at runtime.
# - Added settings.json to datas so per-user preferences persist after packaging.
# - Increased PYZ optimize level to 2 for faster startups.
# - Added title and backup_dir to COLLECT for better dist organization.

# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['mysql_idle.py'],
    pathex=[],
    binaries=[],
    # Only include assets needed at runtime; confidential keys never bundled.
    datas=[
        ('assets/mysqlidle.ico', 'assets'),
        ('assets/mysqlidle-logo.png', 'assets'),
        # Persisted per-user settings (never encrypted – passwords are in-memory only).
        ('settings.json', ''),
    ],
    hiddenimports=[
        'pymysql',
        'pymysql.cursors',
        'mobile_companion',
        'decimal',         # Decimal used in cell_to_str
        'collections.deque',  # FeatureGovernor audit trail
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Exclude large stdlib packages we don't use directly.
        'tkinter',
        'unittest',
        'http',
        'xml',
        'multiprocessing',
        'concurrent',
        'shelve',
        'sqlite3',
        'email',
        'json',          # json handled via our own save_config / load_config
        'time',
        'tempfile',
        'pathlib',
        'functools',
        'itertools',
        'operator',
    ],
    noarchive=False,
    optimize=2,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='mysql_idle',
    icon='assets/mysqlidle.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # Professional: include a concise title and backup directory for debug runs.
    title='MySQL IDLE Runtime',
    backup_dir='backup',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='mysql_idle',
    # Professional: organize output into subfolders.
    title='MySQL IDLE Distribution',
    backup_dir='backup',
)
