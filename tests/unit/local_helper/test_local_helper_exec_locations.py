"""可以跑程式的位置規則（ADR-0353 PR 3b）.

使用者資料夾、已知資料夾、PATH 與其他會被你的身分自動載入的位置，本身、裡面、上層都不行；
比原寫法也比實際位置（junction、符號連結、短檔名），讀不到就拒絕。
"""

from __future__ import annotations

import pytest
from touka_local.errors import Refused
from touka_local.exec_locations import KNOWN_FOLDERS, ExecLocations, LocationSources
from touka_local.winapi import KNOWN_FOLDER_IDS

USER = "C:\\Users\\Me"


class Sources:
    """可以改的假來源；``links`` 是「原路徑 → 實際位置」。"""

    def __init__(self) -> None:
        self.known: dict[str, str | None] = dict.fromkeys(KNOWN_FOLDERS)
        self.known.update(
            {
                "Desktop": f"{USER}\\Desktop",
                "Documents": f"{USER}\\Documents",
                "Downloads": f"{USER}\\Downloads",
            }
        )
        self.known_error: str | None = None
        self.path_values: list[str] = ["C:\\Windows\\system32", "C:\\Windows"]
        self.env: dict[str, str] = {"USERPROFILE": USER}
        self.ps_module_values: list[str] = []
        # 登錄（HKCU、HKLM）裡其他環境變數的原文；名稱不分大小寫
        self.registry: dict[str, list[str]] = {}
        self.links: dict[str, str] = {}
        self.missing: set[str] = set()
        self.unreadable: set[str] = set()
        self.profile_children: list[str] = ["Desktop", "Documents", "Downloads", "Music"]
        self.reparse_children: set[str] = set()
        # 記不住權限的磁碟
        self.forgetful: set[str] = set()

    def known_folder(self, name: str) -> str | None:
        if self.known_error == name:
            raise OSError(name)
        return self.known[name]

    def expand(self, value: str) -> str:
        out = value
        for key, val in self.env.items():
            out = out.replace(f"%{key}%", val)
        return out

    def resolve(self, path: str) -> str | None:
        key = path.casefold()
        if key in {p.casefold() for p in self.unreadable}:
            raise PermissionError(path)
        if key in {p.casefold() for p in self.missing}:
            return None
        for source, target in self.links.items():
            if key == source.casefold():
                return target
            if key.startswith(source.casefold() + "\\"):
                return target + path[len(source) :]
        return path

    def registry_values(self, name: str) -> list[str]:
        folded = name.casefold()
        if folded == "path":
            return list(self.path_values)
        if folded == "psmodulepath":
            return list(self.ps_module_values)
        return list(self.registry.get(folded, []))

    def sources(self) -> LocationSources:
        return LocationSources(
            user_profile=USER,
            known_folder=self.known_folder,
            registry_values=self.registry_values,
            environment=lambda: dict(self.env),
            expand=self.expand,
            resolve=self.resolve,
            profile_children=lambda: list(self.profile_children),
            is_reparse=lambda path: path.rsplit("\\", 1)[-1] in self.reparse_children,
            keeps_permissions=lambda anchor: anchor not in self.forgetful,
        )


def test_a_drive_that_forgets_permissions_is_refused(sources) -> None:
    """籠子靠資料夾的權限（ADR-0353 PR 4b）：exFAT 這類磁碟什麼都擋不住。"""
    sources.forgetful.add("D:\\")
    assert _refused(sources, "D:\\AI\\ComfyUI") == "no_permissions"
    _check(sources, "E:\\AI\\ComfyUI")


@pytest.fixture
def sources() -> Sources:
    return Sources()


def _check(sources: Sources, path: str, also: tuple[str, ...] = ()) -> None:
    ExecLocations(sources.sources())(path, also)


def _refused(sources: Sources, path: str, also: tuple[str, ...] = ()) -> str:
    with pytest.raises(Refused) as caught:
        _check(sources, path, also)
    return caught.value.code


@pytest.mark.parametrize(
    "path",
    [
        "C:\\Users",
        "C:\\Users\\Me",
        "C:\\Users\\Me\\Projects\\ComfyUI",
        "C:\\Users\\Other\\x",
        "C:\\",
        "C:\\Windows\\system32",
    ],
)
def test_user_folders_and_path_folders_are_refused(sources, path) -> None:
    assert _refused(sources, path) == "exec_location"


def test_an_ordinary_place_is_fine(sources) -> None:
    _check(sources, "D:\\AI\\ComfyUI")


def test_a_documents_folder_moved_with_a_junction_is_refused(sources) -> None:
    sources.links[f"{USER}\\Documents"] = "D:\\Docs"
    for path in ("D:\\Docs", "D:\\Docs\\x", "D:\\"):
        assert _refused(sources, path) == "exec_location"
    _check(sources, "D:\\AI")


def test_a_known_folder_registered_elsewhere_is_refused(sources) -> None:
    sources.known["Documents"] = "E:\\MyDocs"
    assert _refused(sources, "E:\\MyDocs\\x") == "exec_location"
    assert _refused(sources, "E:\\") == "exec_location"


def test_a_reparse_child_of_the_user_folder_is_refused_where_it_points(sources) -> None:
    sources.profile_children.append("stuff")
    sources.reparse_children.add("stuff")
    sources.links[f"{USER}\\stuff"] = "D:\\stuff"
    assert _refused(sources, "D:\\stuff\\a") == "exec_location"


@pytest.mark.parametrize("path", ["D:\\tools", "D:\\tools\\bin", "D:\\"])
def test_path_entries_their_inside_and_parents_are_refused(sources, path) -> None:
    sources.path_values.append("D:\\tools")
    assert _refused(sources, path) == "exec_location"


def test_path_entries_with_variables_are_expanded(sources) -> None:
    sources.env["TOOLS"] = "D:\\tools"
    sources.path_values.append("%TOOLS%\\bin")
    assert _refused(sources, "D:\\tools\\bin") == "exec_location"


def test_a_variable_that_does_not_exist_makes_the_check_fail(sources) -> None:
    sources.path_values.append("%NOPE%\\bin")
    assert _refused(sources, "D:\\AI") == "locations_unreadable"


def test_a_short_name_in_path_is_compared_by_its_real_place(sources) -> None:
    sources.path_values.append("D:\\PROGRA~1\\x")
    sources.links["D:\\PROGRA~1"] = "D:\\Programs Here"
    assert _refused(sources, "D:\\Programs Here\\x") == "exec_location"


def test_a_missing_path_entry_is_compared_as_written(sources) -> None:
    sources.path_values.append("D:\\gone")
    sources.missing.add("D:\\gone")
    assert _refused(sources, "D:\\gone") == "exec_location"
    _check(sources, "D:\\AI")


def test_a_place_that_cannot_be_resolved_makes_the_check_fail(sources) -> None:
    sources.path_values.append("D:\\locked")
    sources.unreadable.add("D:\\locked")
    assert _refused(sources, "D:\\AI") == "locations_unreadable"


def test_path_is_read_again_on_every_check(sources) -> None:
    checker = ExecLocations(sources.sources())
    checker("D:\\AI\\ComfyUI")
    sources.path_values.append("D:\\AI\\ComfyUI\\venv\\Scripts")
    with pytest.raises(Refused):
        checker("D:\\AI\\ComfyUI")


@pytest.mark.parametrize(
    ("variable", "value", "path"),
    [
        ("HOME", "D:\\home", "D:\\home\\x"),
        ("XDG_CONFIG_HOME", "D:\\cfg", "D:\\cfg"),
        ("GIT_CONFIG_GLOBAL", "D:\\git\\config", "D:\\git"),
        ("GIT_CONFIG_SYSTEM", "D:\\gitsys\\gitconfig", "D:\\gitsys"),
        ("PYTHONHOME", "D:\\pyhome", "D:\\pyhome\\Lib"),
        ("PYTHONUSERBASE", "D:\\pyuser", "D:\\pyuser"),
    ],
)
def test_other_places_your_tools_load_from_are_refused(sources, variable, value, path) -> None:
    sources.env[variable] = value
    assert _refused(sources, path) == "exec_location"


def test_powershell_module_paths_are_refused(sources) -> None:
    sources.ps_module_values.append("D:\\psmods;%USERPROFILE%\\Documents\\x")
    assert _refused(sources, "D:\\psmods\\a") == "exec_location"


def test_a_powershell_profile_linked_elsewhere_is_refused(sources) -> None:
    profile = f"{USER}\\Documents\\PowerShell\\Microsoft.PowerShell_profile.ps1"
    sources.links[profile] = "D:\\dotfiles\\profile.ps1"
    assert _refused(sources, "D:\\dotfiles") == "exec_location"


def test_a_git_config_linked_elsewhere_is_refused(sources) -> None:
    sources.links[f"{USER}\\.config\\git\\config"] = "D:\\dotfiles\\git\\config"
    assert _refused(sources, "D:\\dotfiles\\git") == "exec_location"


def test_onedrive_that_is_not_set_up_is_skipped(sources) -> None:
    sources.known["OneDrive"] = None
    _check(sources, "D:\\AI")


def test_a_known_folder_that_cannot_be_read_makes_the_check_fail(sources) -> None:
    sources.known_error = "Startup"
    assert _refused(sources, "D:\\AI") == "locations_unreadable"


def test_every_known_folder_has_an_id() -> None:
    assert tuple(KNOWN_FOLDER_IDS) == KNOWN_FOLDERS


# --- 審查後補的（ADR-0353 PR 3b DEV-B）---


def test_a_folder_reached_through_a_substituted_drive_is_refused(sources) -> None:
    """subst 磁碟代號：字串看不出來在「文件」裡，實際位置看得出來。"""
    sources.links["X:"] = f"{USER}\\Documents"
    assert _refused(sources, "X:\\proj") == "not_real_place"


def test_the_helpers_own_folders_are_compared_by_where_they_really_are(sources) -> None:
    sources.links[f"{USER}\\AppData\\Local"] = "D:\\Moved\\Local"
    also = (f"{USER}\\AppData\\Local\\ToukaLocal",)
    assert _refused(sources, "D:\\Moved\\Local\\ToukaLocal", also) == "exec_location"
    assert _refused(sources, "D:\\Moved", also) == "exec_location"


def test_a_profile_folder_linked_elsewhere_counts_before_any_profile_exists(sources) -> None:
    folder = f"{USER}\\Documents\\PowerShell"
    sources.links[folder] = "D:\\dotfiles\\pwsh"
    sources.missing.update(
        {f"{folder}\\profile.ps1", f"{folder}\\Microsoft.PowerShell_profile.ps1"}
    )
    assert _refused(sources, "D:\\dotfiles") == "exec_location"


def test_a_path_entry_under_a_link_counts_before_it_exists(sources) -> None:
    sources.path_values.append("C:\\tools\\bin")
    sources.links["C:\\tools"] = "D:\\AI\\x"
    sources.missing.add("C:\\tools\\bin")
    assert _refused(sources, "D:\\AI\\x") == "exec_location"


def test_a_dangling_link_makes_the_check_fail(sources) -> None:
    sources.path_values.append("D:\\dl\\bin")
    sources.missing.update({"D:\\dl\\bin", "D:\\dl"})
    sources.reparse_children.add("dl")
    assert _refused(sources, "E:\\x") == "locations_unreadable"


def test_dots_in_a_path_entry_are_resolved_first(sources) -> None:
    sources.path_values.append("D:\\AI\\y\\..\\x\\bin")
    assert _refused(sources, "D:\\AI\\x") == "exec_location"


def test_a_long_path_prefix_in_a_path_entry_is_understood(sources) -> None:
    sources.path_values.append("\\\\?\\D:\\tools")
    assert _refused(sources, "D:\\tools") == "exec_location"


def test_variables_are_expanded_before_the_list_is_split(sources) -> None:
    sources.env["TOOLS"] = "D:\\t1;D:\\t2"
    sources.path_values.append("%TOOLS%")
    assert _refused(sources, "D:\\t2") == "exec_location"


@pytest.mark.parametrize(
    ("variable", "value", "path"),
    [
        ("PYTHONPATH", "D:\\py;D:\\py2", "D:\\py2"),
        ("NODE_PATH", "D:\\node", "D:\\node"),
        ("PYTHONSTARTUP", "D:\\st\\start.py", "D:\\st"),
        ("GIT_EXEC_PATH", "D:\\gitexec", "D:\\gitexec"),
        ("GIT_TEMPLATE_DIR", "D:\\tmpl", "D:\\tmpl"),
        ("TEMP", "D:\\temp", "D:\\temp"),
        ("TMP", "D:\\tmp", "D:\\tmp"),
        ("HOME", "D:\\home", "D:\\home"),
        ("GIT_CONFIG_GLOBAL", "D:\\cfg\\gitconfig", "D:\\cfg"),
    ],
)
def test_variables_saved_in_the_registry_are_read_on_every_check(
    sources, variable, value, path
) -> None:
    _check(sources, path)
    sources.registry[variable.casefold()] = [value, ""]
    assert _refused(sources, path) == "exec_location"


def test_variable_names_are_matched_without_case(sources) -> None:
    """行程的環境變數複製成 dict 時名稱是大寫（Windows）。"""
    sources.env["PSMODULEPATH"] = "D:\\psm"
    sources.env["XDG_config_HOME"] = "D:\\xdg"
    assert _refused(sources, "D:\\psm") == "exec_location"
    assert _refused(sources, "D:\\xdg") == "exec_location"


def test_an_unreadable_place_says_which_one(sources) -> None:
    """讀不到時說是哪一項，人才知道要修哪裡（例如 PATH 裡拔掉的隨身碟）。"""
    sources.path_values.append("D:\\locked")
    sources.unreadable.add("D:\\locked")
    with pytest.raises(Refused) as caught:
        _check(sources, "E:\\x")
    assert caught.value.code == "locations_unreadable"
    assert caught.value.detail == "D:\\locked"


def test_a_long_unreadable_value_is_cut(sources) -> None:
    sources.path_values.append("%NOPE%" + ";D:\\x" * 200)
    with pytest.raises(Refused) as caught:
        _check(sources, "E:\\x")
    assert caught.value.code == "locations_unreadable"
    assert len(caught.value.detail) == 200
