"""設定ファイルと APIキーの読み込み。

APIキーは次の順に探す(docs/PLAN.md 2.3節)。キーの値はエラーにもログにも出さない。
  1. 環境変数 ER_API_KEY
  2. config.json の api_key_file に書かれたパス
  3. 既定のパス <アプリのルート>/data/private/my_x_api_key.txt
"""

import json
import os
import sys
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_DIR_NAME = "er_encounter_search"
CONFIG_FILE_NAME = "config.json"
DB_FILE_NAME = "encounters.db"
ENV_API_KEY = "ER_API_KEY"
DEFAULT_API_KEY_RELATIVE_PATH = Path("data") / "private" / "my_x_api_key.txt"
DEFAULT_RATE_PER_SEC = 1.0
DEFAULT_TARGET_MODES = (2, 3)
# 方式A の検索結果から bot を除くか(PLAN.md 2.1節。実データで判定できると分かったので既定は ON)
DEFAULT_EXCLUDE_BOTS = True


class ConfigError(Exception):
    """設定ファイルの内容が不正。"""


class ApiKeyNotFoundError(Exception):
    """APIキーがどこにも見つからない。"""


@dataclass
class AppConfig:
    """config.json の内容。"""

    my_nickname: str | None = None
    rate_per_sec: float = DEFAULT_RATE_PER_SEC
    target_modes: list[int] = field(default_factory=lambda: list(DEFAULT_TARGET_MODES))
    db_path: str | None = None
    api_key_file: str | None = None
    exclude_bots: bool = DEFAULT_EXCLUDE_BOTS


@dataclass(frozen=True)
class ApiKeyResult:
    """見つかった APIキーと、その場所の説明(画面やログにはこちらだけを出す)。"""

    value: str
    source: str

    def __repr__(self) -> str:
        # キーの値を repr に出さない
        return f"ApiKeyResult(source={self.source!r})"


def getAppRoot() -> Path:
    """アプリのルート。ソース実行時はリポジトリのルート、exe 実行時は exe のあるフォルダ。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # src/er_encounter_search/config.py から3つ上がリポジトリのルート
    return Path(__file__).resolve().parents[2]


def getConfigDir(env: Mapping[str, str] | None = None) -> Path:
    """設定ファイルと DB の既定の保存先(%APPDATA%/er_encounter_search)。"""
    env = os.environ if env is None else env
    appdata = env.get("APPDATA")
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / APP_DIR_NAME


def getConfigPath(config_dir: Path | None = None) -> Path:
    return (config_dir if config_dir is not None else getConfigDir()) / CONFIG_FILE_NAME


def loadConfig(path: Path) -> AppConfig:
    """設定ファイルを読む。ファイルがなければ既定値を返す。"""
    if not path.exists():
        return AppConfig()
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise ConfigError(f"設定ファイルを読めません: {path}") from error
    if not isinstance(raw, dict):
        raise ConfigError(f"設定ファイルの形式が不正です: {path}")

    config = AppConfig()
    my_nickname = raw.get("my_nickname")
    if my_nickname is not None:
        if not isinstance(my_nickname, str):
            raise ConfigError("my_nickname は文字列にしてください")
        config.my_nickname = my_nickname.strip() or None

    rate = raw.get("rate_per_sec", DEFAULT_RATE_PER_SEC)
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or rate <= 0:
        raise ConfigError("rate_per_sec は正の数にしてください")
    config.rate_per_sec = float(rate)

    modes = raw.get("target_modes", list(DEFAULT_TARGET_MODES))
    if not isinstance(modes, list) or not all(
        isinstance(mode, int) and not isinstance(mode, bool) for mode in modes
    ):
        raise ConfigError("target_modes は整数の配列にしてください")
    config.target_modes = modes

    exclude_bots = raw.get("exclude_bots", DEFAULT_EXCLUDE_BOTS)
    if not isinstance(exclude_bots, bool):
        raise ConfigError("exclude_bots は true か false にしてください")
    config.exclude_bots = exclude_bots

    for key in ("db_path", "api_key_file"):
        value = raw.get(key)
        if value is not None and not isinstance(value, str):
            raise ConfigError(f"{key} は文字列にしてください")
        setattr(config, key, value or None)
    return config


def saveConfig(config: AppConfig, path: Path) -> None:
    """設定ファイルを書く(一時ファイルに書いてから置き換える)。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(
        json.dumps(asdict(config), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temp_path.replace(path)


def resolveDbPath(config: AppConfig, config_dir: Path | None = None) -> Path:
    if config.db_path:
        return Path(config.db_path)
    return (config_dir if config_dir is not None else getConfigDir()) / DB_FILE_NAME


def _readKeyFile(path: Path) -> str | None:
    """キーのファイルを読む。ないか空なら None。BOM と前後の空白・改行を取り除く。"""
    if not path.is_file():
        return None
    try:
        value = path.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return None
    return value or None


def resolveApiKey(
    config: AppConfig,
    env: Mapping[str, str] | None = None,
    app_root: Path | None = None,
) -> ApiKeyResult:
    """APIキーを決められた順に探す。見つからなければ ApiKeyNotFoundError。"""
    env = os.environ if env is None else env
    searched: list[str] = []

    env_value = (env.get(ENV_API_KEY) or "").strip()
    if env_value:
        return ApiKeyResult(env_value, f"環境変数 {ENV_API_KEY}")
    searched.append(f"環境変数 {ENV_API_KEY}")

    candidates: list[Path] = []
    if config.api_key_file:
        candidates.append(Path(config.api_key_file))
    root = app_root if app_root is not None else getAppRoot()
    candidates.append(root / DEFAULT_API_KEY_RELATIVE_PATH)

    for path in candidates:
        value = _readKeyFile(path)
        if value is not None:
            return ApiKeyResult(value, f"ファイル {path}")
        searched.append(f"ファイル {path}")

    raise ApiKeyNotFoundError(
        "APIキーが見つかりません。次の場所を探しました: " + " / ".join(searched)
    )


def describeApiKeyStatus(
    config: AppConfig,
    env: Mapping[str, str] | None = None,
    app_root: Path | None = None,
) -> str:
    """APIキーの状態を、画面や端末に出す文にする。キーの値は入れず、見つかった場所だけを書く。"""
    try:
        key = resolveApiKey(config, env, app_root)
    except ApiKeyNotFoundError as error:
        return str(error)
    return f"見つかりました({key.source})"
