# PyInstaller spec for a stable, fast-starting one-folder desktop build.
# Build with: pyinstaller --clean mysql_idle.spec
# Output: dist/mysql_idle/mysql_idle.exe on Windows.
#
# No icon - using default Tkinter icon.

# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['mysql_idle.py'],
    pathex=[],
    binaries=[],
    # Only include assets needed at runtime; confidential keys never bundled.
    datas=[],
    hiddenimports=[
        'pymysql',
        'pymysql.cursors',
        'mobile_companion',
        'decimal',         # Decimal used in cell_to_str
        'collections.deque',  # FeatureGovernor audit trail
        'operator',        # Required by EXE runtime
    ],
    hookpath=[],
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
    # No icon - use default Tkinter
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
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
    title='MySQL IDLE Distribution',
    backup_dir='backup',
)