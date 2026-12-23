"""設定の項目の定義(setting_items.py)のテスト。

項目を足すときに直すのが AppConfig だけで済むこと(docs/PLAN_REFACTORING.md の R2-3)を、
AppConfig に偽の項目を足した型に差し替えて確かめる。
"""

import json
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import ttk

import pytest

from er_encounter_search import __main__ as cli
from er_encounter_search import config as config_module
from er_encounter_search.config import AppConfig, loadConfig
from er_encounter_search.gui.settings_dialog import SettingsDialog
from er_encounter_search.setting_items import (
    FlagItem,
    NumberItem,
    SettingItem,
    iterSettings,
    settingField,
)


@dataclass
class ExtendedConfig(AppConfig):
    """AppConfig に、2つの項目を足したもの。"""

    show_hints: bool = settingField(True, FlagItem(label="ヒントを出す", cli_help="ヒントを出すか"))
    min_games: float = settingField(
        5.0, NumberItem(label="最少の試合数", form_min=1, form_max=100, cli_help="最少の試合数")
    )


@pytest.fixture
def extended(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(config_module, "getAppRoot", lambda: tmp_path / "app")
    monkeypatch.delenv("ER_API_KEY", raising=False)
    # 定義を差し替えるだけ(読み込み、保存、画面、CLI のコードは変えない)
    monkeypatch.setattr(config_module, "AppConfig", ExtendedConfig)
    monkeypatch.setattr(cli, "AppConfig", ExtendedConfig)
    return config_module.getConfigPath()


def testNewItemWorksInFileAndCli(extended, capsys):
    assert cli.main(["config", "--show-hints", "off", "--min-games", "10"]) == cli.EXIT_OK
    output = capsys.readouterr().out
    assert "show_hints  : off(ヒントを出す)" in output
    config = loadConfig(extended)
    assert isinstance(config, ExtendedConfig)
    assert (config.show_hints, config.min_games) == (False, 10.0)

    extended.write_text('{"min_games": "x"}', encoding="utf-8")
    config = loadConfig(extended)
    assert config.min_games == 5.0
    assert config.problems == (
        "設定ファイルの min_games は、正の数にしてください。今は既定値の 5 を使っています",
    )

    assert cli.main(["config", "--min-games", "0"]) == cli.EXIT_CONFIG_ERROR
    assert "min_games は正の数にしてください" in capsys.readouterr().err


def testNewItemWorksInTheSettingsWindow(extended, tmp_path):
    try:
        root = tk.Tk()
    except tk.TclError as error:
        pytest.skip(f"Tk を起動できません: {error}")
    root.withdraw()
    saved: list[AppConfig] = []
    try:
        dialog = SettingsDialog(
            root,
            config=ExtendedConfig(my_nickname="偽の名前"),
            data_dir=extended.parent,
            default_data_dir=extended.parent,
            app_dir=tmp_path,
            on_saved=saved.append,
        )
        dialog.window.withdraw()
        labels = [
            str(child.cget("text"))
            for frame in dialog.window.winfo_children()
            for child in frame.winfo_children()
            if isinstance(child, ttk.Label | ttk.Checkbutton)
        ]
        assert "ヒントを出す" in labels and "最少の試合数:" in labels
        dialog.fields["show_hints"].set(False)
        dialog.fields["min_games"].set("500")
        dialog.save()
        assert dialog.error_var.get() == "「最少の試合数」は、1〜100 で入力してください"
        dialog.fields["min_games"].set("20")
        dialog.save()
    finally:
        root.destroy()
    assert len(saved) == 1
    written = json.loads(Path(extended).read_text(encoding="utf-8"))
    assert (written["show_hints"], written["min_games"]) == (False, 20.0)


def testEveryItemOfAppConfigRoundTrips():
    # 既定値は、設定ファイル、画面、どちらを通しても変わらない
    config = AppConfig(my_nickname="偽の名前")
    names = []
    for name, item in iterSettings(config):
        assert isinstance(item, SettingItem)
        value = getattr(config, name)
        assert item.read(json.loads(json.dumps(value))) == value
        if item.in_form:
            assert item.fromForm(item.toForm(value), value) == value
        if item.cli_help is not None:
            assert item.fromCli(item.describe(value)) == value
        names.append(name)
    assert names == [
        "my_nickname",
        "rate_per_sec",
        "target_modes",
        "api_key_file",
        "exclude_bots",
        "write_log",
    ]


def testListDefaultsAreNotShared():
    first = AppConfig()
    first.target_modes.append(6)
    assert AppConfig().target_modes == [2, 3]
