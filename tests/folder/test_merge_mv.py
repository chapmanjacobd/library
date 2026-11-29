import io
import os
import socket
from pathlib import Path

import pytest

from library.__main__ import library as lb
from library.utils import arggroups, consts, devices, objects, path_utils
from tests.conftest import read_relative_file_tree_dict


@pytest.mark.parametrize("file_over_file", objects.class_enum(arggroups.FileOverFile))
def test_file_over_file(file_over_file, temp_file_tree):
    src1 = temp_file_tree({"file4.txt": "5"})
    dest = temp_file_tree({"file4.txt": "4"})

    src1_inodes = read_relative_file_tree_dict(src1, inodes=False)
    dest_inodes = read_relative_file_tree_dict(dest, inodes=False)

    cmd = ["merge-mv"]
    cmd += ["--file-over-file", file_over_file]
    cmd += [src1, dest]

    if file_over_file == arggroups.FileOverFile.DELETE_DEST_ASK:
        with pytest.raises(devices.InteractivePrompt):
            lb(cmd)
        return
    else:
        lb(cmd)

    target_inodes = read_relative_file_tree_dict(dest, inodes=False)
    if file_over_file == arggroups.FileOverFile.SKIP:
        assert target_inodes == dest_inodes
    elif file_over_file == arggroups.FileOverFile.DELETE_SRC:
        assert target_inodes == dest_inodes
    elif file_over_file == arggroups.FileOverFile.DELETE_DEST:
        assert target_inodes == src1_inodes
    elif file_over_file == arggroups.FileOverFile.RENAME_SRC:
        assert target_inodes == {"file4.txt": "4", "file4_1.txt": "5"}
    elif file_over_file == arggroups.FileOverFile.RENAME_DEST:
        assert target_inodes == {"file4_1.txt": "4", "file4.txt": "5"}
    else:
        raise NotImplementedError


@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_no_clobber_skips_existing_file(subcommand, temp_file_tree):
    src = temp_file_tree({"file4.txt": "5"})
    dest = temp_file_tree({"file4.txt": "4"})

    lb([subcommand, "--no-clobber", src, dest])

    assert (Path(dest) / "file4.txt").read_text() == "4"
    assert (Path(src) / "file4.txt").read_text() == "5"


@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_no_clobber_copies_new_files(subcommand, temp_file_tree):
    src = temp_file_tree({"file4.txt": "5", "new.txt": "new"})
    dest = temp_file_tree({"file4.txt": "4"})

    lb([subcommand, "--no-clobber", src, dest])

    assert (Path(dest) / "file4.txt").read_text() == "4"
    assert (Path(dest) / "new.txt").read_text() == "new"
    if subcommand == "merge-mv":
        assert not (Path(src) / "new.txt").exists()
    else:
        assert (Path(src) / "new.txt").read_text() == "new"


@pytest.mark.parametrize("file_over_folder", objects.class_enum(arggroups.FileOverFolder))
def test_file_over_folder(file_over_folder, temp_file_tree):
    src1 = temp_file_tree({"f1": "1"})
    dest = temp_file_tree({"f1": {"file2": "2"}})

    src1_inodes = read_relative_file_tree_dict(src1, inodes=False)
    dest_inodes = read_relative_file_tree_dict(dest, inodes=False)

    cmd = ["merge-mv"]
    cmd += ["--file-over-file", "skip"]
    cmd += ["--file-over-folder", file_over_folder]
    cmd += [src1, dest]
    lb(cmd)

    target_inodes = read_relative_file_tree_dict(dest, inodes=False)
    if file_over_folder == arggroups.FileOverFolder.SKIP:
        assert target_inodes == dest_inodes
    elif file_over_folder == arggroups.FileOverFolder.DELETE_SRC:
        assert target_inodes == dest_inodes
    elif file_over_folder == arggroups.FileOverFolder.DELETE_DEST:
        assert target_inodes == src1_inodes
    elif file_over_folder == arggroups.FileOverFolder.RENAME_SRC:
        assert target_inodes == {"f1": {"file2": "2"}, "f1_1": "1"}
    elif file_over_folder == arggroups.FileOverFolder.RENAME_DEST:
        assert target_inodes == {"f1_1": {"file2": "2"}, "f1": "1"}
    elif file_over_folder == arggroups.FileOverFolder.MERGE:
        assert target_inodes == {"f1": {"file2": "2", "f1": "1"}}
    else:
        raise NotImplementedError


@pytest.mark.parametrize("folder_over_file", objects.class_enum(arggroups.FolderOverFile))
def test_folder_over_file(folder_over_file, temp_file_tree):
    src1 = temp_file_tree({"f1": {"file2": "2"}})
    dest = temp_file_tree({"f1": "1"})

    src1_inodes = read_relative_file_tree_dict(src1, inodes=False)
    dest_inodes = read_relative_file_tree_dict(dest, inodes=False)

    cmd = ["merge-mv"]
    cmd += ["--file-over-file", "skip"]
    cmd += ["--folder-over-file", folder_over_file]
    cmd += [src1, dest]
    lb(cmd)

    target_inodes = read_relative_file_tree_dict(dest, inodes=False)
    if folder_over_file == arggroups.FolderOverFile.SKIP:
        assert target_inodes == dest_inodes
    elif folder_over_file == arggroups.FolderOverFile.DELETE_SRC:
        assert target_inodes == dest_inodes
    elif folder_over_file == arggroups.FolderOverFile.DELETE_DEST:
        assert target_inodes == src1_inodes
    elif folder_over_file == arggroups.FolderOverFile.RENAME_DEST:
        assert target_inodes == {"f1_1": "1", "f1": {"file2": "2"}}
    elif folder_over_file == arggroups.FolderOverFile.MERGE:
        assert target_inodes == {"f1": {"f1": "1", "file2": "2"}}
    else:
        raise NotImplementedError


simple_file_tree = {
    "folder1": {"file1.txt": "1", "file4.txt": {"file2.txt": "2"}},
    "folder2": {".hidden": "3"},
    "file4.txt": "4",
}


def _make_merge_source(temp_file_tree, src_type):
    if src_type == "not_exist":
        return temp_file_tree({})
    if src_type in ("file", "parent"):
        return temp_file_tree({"file4.txt": "5"})
    return temp_file_tree(simple_file_tree | {"file4.txt": "5"})


def _make_merge_source_arg(src1, src_type):
    if src_type in ("file", "parent"):
        return src1 + os.sep + "file4.txt"
    if src_type == "folder":
        return src1 + os.sep
    return src1


def _make_merge_destination(temp_file_tree, dest_type):
    dest = temp_file_tree({} if dest_type == "not_exist" else simple_file_tree)
    if dest_type == "clobber_file":
        return dest, os.path.join(dest, "file4.txt")
    if dest_type == "clobber_folder":
        return dest, os.path.join(dest, "folder1")
    return dest, dest


def _make_merge_command(src_type, dest_opt, file_over_file_mode):
    cmd = ["merge-mv", "--file-over-file", file_over_file_mode]
    if src_type == "parent":
        cmd += ["--parent"]
    elif src_type == "bsd":
        cmd += ["--bsd"]
    cmd += {
        "folder": ["--dest-folder"],
        "bsd": ["--dest-bsd"],
        "file": ["--dest-file"],
    }[dest_opt]
    return cmd


@pytest.mark.parametrize("src_type", ["folder", "bsd", "file", "parent", "not_exist"])
@pytest.mark.parametrize("dest_type", ["not_exist", "folder_merge", "clobber_folder", "clobber_file"])
@pytest.mark.parametrize("dest_opt", ["folder", "bsd", "file"])
@pytest.mark.parametrize("file_over_file_mode", ["delete-dest-hash rename-src", "delete-dest", "skip"])
def test_merge(assert_unchanged, src_type, dest_type, dest_opt, file_over_file_mode, temp_file_tree):
    src1 = _make_merge_source(temp_file_tree, src_type)
    src1_arg = _make_merge_source_arg(src1, src_type)
    dest, dest_arg = _make_merge_destination(temp_file_tree, dest_type)
    cmd = _make_merge_command(src_type, dest_opt, file_over_file_mode)

    src1_before = read_relative_file_tree_dict(src1, inodes=False)
    src1_before = objects.replace_key_in_dict(src1_before, path_utils.basename(src1), "src1")
    dest_before = read_relative_file_tree_dict(dest, inodes=False)
    dest_before = objects.replace_key_in_dict(dest_before, path_utils.basename(dest), "dest")

    lb([*cmd, src1_arg, dest_arg])

    if os.path.exists(src1):
        src1_after = read_relative_file_tree_dict(src1, inodes=False)
    else:
        src1_after = {}
    src1_after = objects.replace_key_in_dict(src1_after, path_utils.basename(src1), "src1")
    dest_after = read_relative_file_tree_dict(dest, inodes=False)
    dest_after = objects.replace_keys_in_dict(
        dest_after, {path_utils.basename(src1): "src1", path_utils.basename(dest): "dest"}
    )

    assert_unchanged(
        {
            "src1_before": src1_before,
            "dest_before": dest_before,
            "command": " ".join(
                [
                    *cmd,
                    f"{src1_arg.replace(src1, '/src1').replace(os.sep, '/')}:{src_type}",
                    f"{dest_arg.replace(dest, '/dest').replace(os.sep, '/')}:{dest_type}",
                ]
            ),
            "src1_after": src1_after,
            "dest_after": dest_after,
        }
    )


def test_stdin_blank_lines_do_not_expand_cwd(monkeypatch, tmp_path, temp_file_tree):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "cwd-file.txt").write_text("cwd")

    src = temp_file_tree({"file.txt": "src"})
    dest = temp_file_tree({})
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{src}{os.sep}file.txt\n\n"))

    lb(["merge-mv", "-", dest + os.sep])

    assert (Path(dest) / "file.txt").read_text() == "src"
    assert not (Path(dest) / "cwd-file.txt").exists()


@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_merge_two_simple_folders(subcommand, temp_file_tree):
    src1 = temp_file_tree(simple_file_tree)
    src2 = temp_file_tree(simple_file_tree | {"file4.txt": "5"})
    src1_inodes = read_relative_file_tree_dict(src1, inodes=subcommand == "merge-mv")
    src2_inodes = read_relative_file_tree_dict(src2, inodes=subcommand == "merge-mv")

    target = temp_file_tree({})
    lb([subcommand, "--bsd", src1, src2, target])

    if subcommand == "merge-cp":
        assert read_relative_file_tree_dict(src1, inodes=False) == src1_inodes
        assert read_relative_file_tree_dict(src2, inodes=False) == src2_inodes
    else:
        assert not os.path.exists(src1)
        assert not os.path.exists(src2)

    expected = {Path(src1).name: src1_inodes} | {Path(src2).name: src2_inodes}
    assert read_relative_file_tree_dict(target, inodes=subcommand == "merge-mv") == expected


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Unix domain sockets are not available on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_non_regular_file_skipped(subcommand, temp_file_tree):
    src = temp_file_tree({"file4.txt": "4"})
    sock_path = os.path.join(src, "test.sock")

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(sock_path)
    try:
        dest = temp_file_tree({})
        lb([subcommand, src + os.sep, dest])

        assert (Path(dest) / "file4.txt").exists()
        assert not (Path(dest) / "test.sock").exists()
    finally:
        sock.close()


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_symlinks_preserved(subcommand, temp_file_tree):
    src = temp_file_tree({"subdir": {"target.txt": "4"}})
    os.symlink(os.path.join("subdir", "target.txt"), os.path.join(src, "link.txt"))
    os.symlink("subdir", os.path.join(src, "linkdir"))
    os.symlink("missing.txt", os.path.join(src, "broken.txt"))

    dest = temp_file_tree({})
    lb([subcommand, src + os.sep, dest])

    assert (Path(dest) / "subdir" / "target.txt").read_text() == "4"

    link = Path(dest) / "link.txt"
    assert link.is_symlink()
    assert os.readlink(link) == os.path.join("subdir", "target.txt")

    linkdir = Path(dest) / "linkdir"
    assert linkdir.is_symlink()
    assert os.readlink(linkdir) == "subdir"

    broken = Path(dest) / "broken.txt"
    assert broken.is_symlink()
    assert os.readlink(broken) == "missing.txt"


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_explicit_symlinks_followed(subcommand, temp_file_tree):
    target = temp_file_tree({"target.txt": "4", "subdir": {"nested.txt": "nested"}})
    src = temp_file_tree({})

    link = os.path.join(src, "link.txt")
    os.symlink(os.path.join(target, "target.txt"), link)
    linkdir = os.path.join(src, "linkdir")
    os.symlink(os.path.join(target, "subdir"), linkdir)

    dest = temp_file_tree({})
    lb([subcommand, link, linkdir, dest])

    dest_link = Path(dest) / "link.txt"
    assert not dest_link.is_symlink()
    assert dest_link.read_text() == "4"

    dest_linkdir = Path(dest) / "nested.txt"
    assert dest_linkdir.read_text() == "nested"

    if subcommand == "merge-cp":
        assert os.path.islink(link)
        assert os.path.islink(linkdir)
        assert (Path(target) / "target.txt").read_text() == "4"
        assert (Path(target) / "subdir" / "nested.txt").read_text() == "nested"
    else:
        assert not os.path.lexists(link)
        assert not os.path.lexists(linkdir)
        assert not (Path(target) / "target.txt").exists()
        assert not (Path(target) / "subdir" / "nested.txt").exists()


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
def test_explicit_dangling_symlink_not_deleted_by_move(temp_file_tree):
    src = temp_file_tree({})
    link = os.path.join(src, "link.txt")
    os.symlink("missing.txt", link)

    dest = temp_file_tree({})
    lb(["merge-mv", link, dest])

    assert os.path.islink(link)
    assert not (Path(dest) / "link.txt").exists()


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
def test_explicit_symlink_overrides_source_policy(temp_file_tree):
    target = temp_file_tree({"target.txt": "4"})
    src = temp_file_tree({})
    link = os.path.join(src, "link.txt")
    os.symlink(os.path.join(target, "target.txt"), link)

    dest = temp_file_tree({})
    lb(["merge-cp", "--source-file-symlinks", "skip", link, dest])

    dest_link = Path(dest) / "link.txt"
    assert not dest_link.is_symlink()
    assert dest_link.read_text() == "4"


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
def test_explicit_destination_symlink_followed(temp_file_tree):
    src = temp_file_tree({"file4.txt": "new"})
    target_dest = temp_file_tree({})
    link_parent = temp_file_tree({})
    dest_link = os.path.join(link_parent, "dest")
    os.symlink(target_dest, dest_link)

    lb(["merge-cp", "--destination-folder-symlinks", "replace", src + os.sep, dest_link + os.sep])

    assert os.path.islink(dest_link)
    assert (Path(target_dest) / "file4.txt").read_text() == "new"


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_source_file_symlinks_skip(subcommand, temp_file_tree):
    outside = temp_file_tree({"target.txt": "target"})
    src = temp_file_tree({"file4.txt": "4"})
    os.symlink(os.path.join(outside, "target.txt"), os.path.join(src, "link.txt"))

    dest = temp_file_tree({})
    lb([subcommand, "--source-file-symlinks", "skip", src + os.sep, dest])

    assert (Path(dest) / "file4.txt").read_text() == "4"
    assert not (Path(dest) / "link.txt").exists()
    assert (Path(outside) / "target.txt").read_text() == "target"


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_source_file_symlinks_follow(subcommand, temp_file_tree):
    outside = temp_file_tree({"target.txt": "target"})
    src = temp_file_tree({})
    link = os.path.join(src, "link.txt")
    os.symlink(os.path.join(outside, "target.txt"), link)

    dest = temp_file_tree({})
    lb([subcommand, "--source-file-symlinks", "follow", src + os.sep, dest])

    dest_link = Path(dest) / "link.txt"
    assert not dest_link.is_symlink()
    assert dest_link.read_text() == "target"

    if subcommand == "merge-cp":
        assert os.path.islink(link)
        assert (Path(outside) / "target.txt").read_text() == "target"
    else:
        assert not os.path.lexists(link)
        assert not (Path(outside) / "target.txt").exists()


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize(
    ("file_policy", "folder_policy"),
    [("follow", "preserve"), ("preserve", "follow")],
)
def test_source_symlink_policies_are_independent(file_policy, folder_policy, temp_file_tree):
    outside = temp_file_tree({"target.txt": "target", "folder": {"nested.txt": "nested"}})
    src = temp_file_tree({})
    os.symlink(os.path.join(outside, "target.txt"), os.path.join(src, "link.txt"))
    os.symlink(os.path.join(outside, "folder"), os.path.join(src, "linkdir"))

    dest = temp_file_tree({})
    lb(
        [
            "merge-cp",
            "--source-file-symlinks",
            file_policy,
            "--source-folder-symlinks",
            folder_policy,
            src + os.sep,
            dest,
        ]
    )

    dest_link = Path(dest) / "link.txt"
    if file_policy == "follow":
        assert not dest_link.is_symlink()
        assert dest_link.read_text() == "target"
    else:
        assert dest_link.is_symlink()
        assert os.readlink(dest_link) == os.path.join(outside, "target.txt")

    dest_linkdir = Path(dest) / "linkdir"
    if folder_policy == "follow":
        assert not dest_linkdir.is_symlink()
        assert (dest_linkdir / "nested.txt").read_text() == "nested"
    else:
        assert dest_linkdir.is_symlink()
        assert os.readlink(dest_linkdir) == os.path.join(outside, "folder")


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_source_folder_symlinks_skip(subcommand, temp_file_tree):
    outside = temp_file_tree({"nested.txt": "nested"})
    src = temp_file_tree({"file4.txt": "4"})
    os.symlink(outside, os.path.join(src, "linkdir"))

    dest = temp_file_tree({})
    lb([subcommand, "--source-folder-symlinks", "skip", src + os.sep, dest])

    assert (Path(dest) / "file4.txt").read_text() == "4"
    assert not (Path(dest) / "linkdir").exists()
    assert (Path(outside) / "nested.txt").read_text() == "nested"


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_source_folder_symlinks_follow(subcommand, temp_file_tree):
    outside = temp_file_tree({"nested.txt": "nested"})
    src = temp_file_tree({})
    linkdir = os.path.join(src, "linkdir")
    os.symlink(outside, linkdir)

    dest = temp_file_tree({})
    lb([subcommand, "--source-folder-symlinks", "follow", src + os.sep, dest])

    dest_linkdir = Path(dest) / "linkdir"
    assert not dest_linkdir.is_symlink()
    assert (dest_linkdir / "nested.txt").read_text() == "nested"

    if subcommand == "merge-cp":
        assert os.path.islink(linkdir)
        assert (Path(outside) / "nested.txt").read_text() == "nested"
    else:
        assert not os.path.lexists(linkdir)
        assert not (Path(outside) / "nested.txt").exists()


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
def test_source_folder_symlink_loop_followed(temp_file_tree):
    src = temp_file_tree({"file4.txt": "4"})
    os.symlink(src, os.path.join(src, "loop"))

    dest = temp_file_tree({})
    lb(["merge-cp", "--source-folder-symlinks", "follow", src + os.sep, dest])

    assert (Path(dest) / "file4.txt").read_text() == "4"
    assert not (Path(dest) / "loop").exists()


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
def test_symlink_over_symlink_rename_dest(temp_file_tree):
    src = temp_file_tree({})
    os.symlink("source-target", os.path.join(src, "link.txt"))

    dest = temp_file_tree({})
    os.symlink("dest-target", os.path.join(dest, "link.txt"))

    lb(["merge-cp", src + os.sep, dest])

    assert os.readlink(Path(dest) / "link.txt") == "source-target"
    assert os.readlink(Path(dest) / "link_1.txt") == "dest-target"


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_file_over_symlink_as_is_default(subcommand, temp_file_tree):
    src = temp_file_tree({"file4.txt": "new"})
    outside = temp_file_tree({"old.txt": "old"})
    dest = temp_file_tree({})
    os.symlink(os.path.join(outside, "old.txt"), os.path.join(dest, "file4.txt"))

    lb([subcommand, src + os.sep, dest])

    dest_file = Path(dest) / "file4.txt"
    assert not dest_file.is_symlink()
    assert dest_file.read_text() == "new"

    dest_link = Path(dest) / "file4_1.txt"
    assert dest_link.is_symlink()
    assert os.readlink(dest_link) == os.path.join(outside, "old.txt")
    assert (Path(outside) / "old.txt").read_text() == "old"


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_file_over_symlink_replace(subcommand, temp_file_tree):
    src = temp_file_tree({"file4.txt": "new"})
    outside = temp_file_tree({"old.txt": "old"})
    dest = temp_file_tree({})
    os.symlink(os.path.join(outside, "old.txt"), os.path.join(dest, "file4.txt"))

    lb([subcommand, "--destination-file-symlinks", "replace", src + os.sep, dest])

    dest_file = Path(dest) / "file4.txt"
    assert not dest_file.is_symlink()
    assert dest_file.read_text() == "new"
    assert not (Path(dest) / "file4_1.txt").exists()
    assert (Path(outside) / "old.txt").read_text() == "old"


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_file_over_symlink_follow(subcommand, temp_file_tree):
    src = temp_file_tree({"file4.txt": "new"})
    outside = temp_file_tree({"old.txt": "old"})
    dest = temp_file_tree({})
    link = os.path.join(dest, "file4.txt")
    os.symlink(os.path.join(outside, "old.txt"), link)

    lb(
        [
            subcommand,
            "--destination-file-symlinks",
            "follow",
            "--file-over-file",
            "delete-dest",
            src + os.sep,
            dest,
        ]
    )

    assert os.path.islink(link)
    assert os.readlink(link) == os.path.join(outside, "old.txt")
    assert (Path(outside) / "old.txt").read_text() == "new"
    assert not (Path(dest) / "file4_1.txt").exists()


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_folder_over_symlink_as_is_default(subcommand, temp_file_tree):
    src = temp_file_tree({"outer": {"file4.txt": "new"}})
    outside = temp_file_tree({"existing.txt": "old"})
    dest = temp_file_tree({})
    link = os.path.join(dest, "outer")
    os.symlink(outside, link)

    lb([subcommand, src + os.sep, dest])

    dest_dir = Path(dest) / "outer"
    assert not dest_dir.is_symlink()
    assert (dest_dir / "file4.txt").read_text() == "new"

    nested_link = dest_dir / "outer"
    assert nested_link.is_symlink()
    assert os.readlink(nested_link) == outside
    assert not (Path(outside) / "file4.txt").exists()
    assert (Path(outside) / "existing.txt").read_text() == "old"


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_folder_over_file_symlink_as_is_uses_folder_over_file(subcommand, temp_file_tree):
    src = temp_file_tree({"outer": {"file4.txt": "new"}})
    outside = temp_file_tree({"old.txt": "old"})
    dest = temp_file_tree({})
    link = os.path.join(dest, "outer")
    os.symlink(os.path.join(outside, "old.txt"), link)

    lb(
        [
            subcommand,
            "--destination-file-symlinks",
            "as-is",
            "--destination-folder-symlinks",
            "replace",
            src + os.sep,
            dest,
        ]
    )

    dest_dir = Path(dest) / "outer"
    assert not dest_dir.is_symlink()
    assert (dest_dir / "file4.txt").read_text() == "new"

    nested_link = dest_dir / "outer"
    assert nested_link.is_symlink()
    assert os.readlink(nested_link) == os.path.join(outside, "old.txt")
    assert (Path(outside) / "old.txt").read_text() == "old"


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_folder_over_file_symlink_replace_uses_file_policy(subcommand, temp_file_tree):
    src = temp_file_tree({"outer": {"file4.txt": "new"}})
    outside = temp_file_tree({"old.txt": "old"})
    dest = temp_file_tree({})
    link = os.path.join(dest, "outer")
    os.symlink(os.path.join(outside, "old.txt"), link)

    lb(
        [
            subcommand,
            "--destination-file-symlinks",
            "replace",
            "--destination-folder-symlinks",
            "follow",
            src + os.sep,
            dest,
        ]
    )

    dest_dir = Path(dest) / "outer"
    assert not dest_dir.is_symlink()
    assert (dest_dir / "file4.txt").read_text() == "new"
    assert not (dest_dir / "outer").exists()
    assert (Path(outside) / "old.txt").read_text() == "old"


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_folder_over_symlink_follow(subcommand, temp_file_tree):
    src = temp_file_tree({"outer": {"file4.txt": "new"}})
    outside = temp_file_tree({"existing.txt": "old"})
    dest = temp_file_tree({})
    link = os.path.join(dest, "outer")
    os.symlink(outside, link)

    lb([subcommand, "--destination-folder-symlinks", "follow", src + os.sep, dest])

    assert os.path.islink(link)
    assert os.readlink(link) == outside
    assert (Path(outside) / "file4.txt").read_text() == "new"
    assert (Path(outside) / "existing.txt").read_text() == "old"


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_folder_over_symlink_replace(subcommand, temp_file_tree):
    src = temp_file_tree({"outer": {"file4.txt": "new"}})
    outside = temp_file_tree({"existing.txt": "old"})
    dest = temp_file_tree({})
    link = os.path.join(dest, "outer")
    os.symlink(outside, link)

    lb([subcommand, "--destination-folder-symlinks", "replace", src + os.sep, dest])

    dest_dir = Path(dest) / "outer"
    assert not dest_dir.is_symlink()
    assert (dest_dir / "file4.txt").read_text() == "new"
    assert not (Path(outside) / "file4.txt").exists()
    assert (Path(outside) / "existing.txt").read_text() == "old"


@pytest.mark.skipif(consts.IS_WINDOWS, reason="Symlink creation may require privileges on Windows")
@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_folder_over_symlink_as_is_uses_folder_over_file(subcommand, temp_file_tree):
    src = temp_file_tree({"outer": {"file4.txt": "new"}})
    outside = temp_file_tree({"existing.txt": "old"})
    dest = temp_file_tree({})
    link = os.path.join(dest, "outer")
    os.symlink(outside, link)

    lb(
        [
            subcommand,
            "--destination-folder-symlinks",
            "as-is",
            "--folder-over-file",
            "delete-dest",
            src + os.sep,
            dest,
        ]
    )

    dest_dir = Path(dest) / "outer"
    assert not dest_dir.is_symlink()
    assert (dest_dir / "file4.txt").read_text() == "new"
    assert not (Path(outside) / "file4.txt").exists()
    assert (Path(outside) / "existing.txt").read_text() == "old"


def test_simulate(temp_file_tree):
    src1 = temp_file_tree(simple_file_tree) + os.sep
    src2 = temp_file_tree(simple_file_tree | {"file4.txt": "5"})
    src1_inodes = read_relative_file_tree_dict(src1)
    src2_inodes = read_relative_file_tree_dict(src2)

    dest = temp_file_tree({})
    lb(["merge-mv", "--simulate", "--bsd", src1, src2, dest])

    # must not modify except for empty folders needed to test clobbering
    assert read_relative_file_tree_dict(src1) == src1_inodes
    assert read_relative_file_tree_dict(src2) == src2_inodes
    assert read_relative_file_tree_dict(dest) == {
        "folder2": {},
        "folder1": {"file4.txt": {}},
        Path(src2).name: {"folder2": {}, "folder1": {"file4.txt": {}}},
    }


def test_simulate_folder_over_file_merge(temp_file_tree):
    src = temp_file_tree({"f1": {"file2": "2"}})
    dest = temp_file_tree({"f1": "1"})
    src_before = read_relative_file_tree_dict(src)
    dest_before = read_relative_file_tree_dict(dest)

    lb(["merge-mv", "--simulate", "--folder-over-file", "merge", src, dest])

    assert read_relative_file_tree_dict(src) == src_before
    assert read_relative_file_tree_dict(dest) == dest_before


def test_simulate_new_file_folder_over_file_merge(temp_file_tree):
    dest = temp_file_tree({"f1": "1"})
    dest_before = read_relative_file_tree_dict(dest)
    args = objects.NoneSpace(simulate=True, folder_over_file=arggroups.FolderOverFile.MERGE)

    destination = str(Path(dest, "f1", "file2"))
    assert devices.clobber_new_file(args, destination) == destination
    assert read_relative_file_tree_dict(dest) == dest_before


def test_simulate_mkdirs(temp_file_tree):
    src1 = temp_file_tree(simple_file_tree) + os.sep
    src1_inodes = read_relative_file_tree_dict(src1)

    dest = temp_file_tree({})
    lb(["merge-mv", "--simulate", src1, dest])

    assert read_relative_file_tree_dict(src1) == src1_inodes
    assert read_relative_file_tree_dict(dest) == {
        "folder1": {
            "file4.txt": {},
        },
        "folder2": {},
    }


def test_filter_folder(temp_file_tree):
    src1 = temp_file_tree(simple_file_tree) + os.sep
    src1_inodes = read_relative_file_tree_dict(src1)

    dest = temp_file_tree({})
    lb(["merge-mv", "-S+1Gi", src1, dest])

    assert read_relative_file_tree_dict(src1) == src1_inodes
    assert read_relative_file_tree_dict(dest) == {}


def test_filter_file(temp_file_tree):
    src1 = temp_file_tree(simple_file_tree) + os.sep
    src1_inodes = read_relative_file_tree_dict(src1)

    dest = temp_file_tree({})
    lb(["merge-mv", "-S+1Gi", src1 + "file4.txt", dest])

    assert read_relative_file_tree_dict(src1) == src1_inodes
    assert read_relative_file_tree_dict(dest) == {}


@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_same_file(subcommand, temp_file_tree):
    src1 = temp_file_tree({"file4.txt": "4"}) + os.sep + "file4.txt"
    src1_inodes = read_relative_file_tree_dict(src1, inodes=subcommand == "merge-mv")

    lb([subcommand, src1, src1])
    assert read_relative_file_tree_dict(src1, inodes=subcommand == "merge-mv") == src1_inodes


@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_same_folder(subcommand, temp_file_tree):
    src1 = temp_file_tree({"file4.txt": "4"})
    src1_inodes = read_relative_file_tree_dict(src1)

    lb([subcommand, src1 + os.sep, src1 + os.sep])
    assert read_relative_file_tree_dict(src1) == src1_inodes


def relmv_run(temp_file_tree, src, use_parent, relative_to):
    file_tree = {"file4.txt": "4"}
    src1 = temp_file_tree(file_tree)
    src1_inodes = read_relative_file_tree_dict(src1)

    src1_file = src1 + os.sep + "file4.txt"

    target = temp_file_tree({})
    command = ["merge-mv"]

    if use_parent:
        command += ["--parent"]

    command += ["--relative-to"]
    if relative_to == "TEMP_DIR":
        command += [consts.TEMP_DIR]
    elif relative_to == "SRC_FILE":
        command += [src1_file]
    elif relative_to == "SRC_FOLDER":
        command += [src1]
    elif relative_to == "TARGET":
        command += [target]
    else:
        command += [relative_to]

    if src == "FILE":
        command += [src1_file]
    else:
        command += [src1]

    command += [target]
    lb(command)
    return src1, src1_inodes, target


@pytest.mark.parametrize("src", ["FILE", "FOLDER"])
@pytest.mark.parametrize("use_parent", [True, False])
@pytest.mark.parametrize(
    "relative_to", ["::", "/", os.sep, "TEMP_DIR", "SRC_FILE", "SRC_FOLDER", "SRC_PARENT", "TARGET"]
)
def test_relmv(temp_file_tree, src, use_parent, relative_to):
    src1, src1_inodes, target = relmv_run(temp_file_tree, src, use_parent, relative_to)

    expected_results = path_utils.build_nested_dir_dict(consts.TEMP_DIR, {Path(src1).name: src1_inodes})
    if relative_to in ("::", "TEMP_DIR"):
        expected_results = {Path(src1).name: src1_inodes}
    if relative_to == "SRC_FOLDER":
        expected_results = src1_inodes
    if src == "FILE" and relative_to == "SRC_FILE":
        expected_results = {Path(target).name: src1_inodes["file4.txt"]}

    assert read_relative_file_tree_dict(target) == expected_results


def test_filter_time_modified(temp_file_tree):
    """Test filtering files by modification time (mtime)."""
    import time

    # Create source files
    src1 = temp_file_tree({"old.txt": "old", "new.txt": "new"})

    # Set old.txt to have an old mtime (10 days ago)
    old_path = Path(src1) / "old.txt"
    old_time = time.time() - (10 * 24 * 60 * 60)  # 10 days ago
    os.utime(old_path, (old_time, old_time))

    dest = temp_file_tree({})

    # Only move files modified within the last 5 days (should only move new.txt)
    lb(["merge-mv", "--modified-within", "5 days", src1 + os.sep, dest])

    # old.txt should still be in src, new.txt should be moved
    assert (Path(src1) / "old.txt").exists()
    assert not (Path(src1) / "new.txt").exists()
    assert (Path(dest) / "new.txt").exists()


def test_filter_time_before(temp_file_tree):
    """Test filtering files by time before a certain date."""
    import time

    # Create source files
    src1 = temp_file_tree({"old.txt": "old", "new.txt": "new"})

    # Set new.txt to have a recent mtime (1 day ago)
    new_path = Path(src1) / "new.txt"
    new_time = time.time() - (1 * 24 * 60 * 60)  # 1 day ago
    os.utime(new_path, (new_time, new_time))

    # Set old.txt to have an old mtime (30 days ago)
    old_path = Path(src1) / "old.txt"
    old_time = time.time() - (30 * 24 * 60 * 60)  # 30 days ago
    os.utime(old_path, (old_time, old_time))

    dest = temp_file_tree({})

    # Only move files modified before 10 days ago (should only move old.txt)
    lb(["merge-mv", "--move-modified-before", "10 days", src1 + os.sep, dest])

    # old.txt should be moved, new.txt should still be in src
    assert not (Path(src1) / "old.txt").exists()
    assert (Path(src1) / "new.txt").exists()
    assert (Path(dest) / "old.txt").exists()


def test_filter_time_combined(temp_file_tree):
    """Test filtering files by combined time criteria."""
    import time

    # Create source files
    src1 = temp_file_tree({"too_old.txt": "too_old", "just_right.txt": "just_right", "too_new.txt": "too_new"})

    # Set different mtimes for each file
    # too_old.txt: 30 days ago
    old_path = Path(src1) / "too_old.txt"
    old_time = time.time() - (30 * 24 * 60 * 60)
    os.utime(old_path, (old_time, old_time))

    # just_right.txt: 5 days ago
    right_path = Path(src1) / "just_right.txt"
    right_time = time.time() - (5 * 24 * 60 * 60)
    os.utime(right_path, (right_time, right_time))

    # too_new.txt: 1 day ago
    new_path = Path(src1) / "too_new.txt"
    new_time = time.time() - (1 * 24 * 60 * 60)
    os.utime(new_path, (new_time, new_time))

    dest = temp_file_tree({})

    # Move files modified between 10 days ago and 2 days ago (should only move just_right.txt)
    lb(["merge-mv", "--modified-before", "2 days", "--move-modified-within", "10 days", src1 + os.sep, dest])

    # Only just_right.txt should be moved
    assert (Path(src1) / "too_old.txt").exists()
    assert not (Path(src1) / "just_right.txt").exists()
    assert (Path(src1) / "too_new.txt").exists()
    assert (Path(dest) / "just_right.txt").exists()


def _simulated_source_names(output: str) -> set[str]:
    return {
        Path(line).name
        for line in output.splitlines()
        if line.startswith(os.sep) and "--> " not in line
    }


@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
@pytest.mark.parametrize(
    "case",
    [
        ("--sizes", "+0", {"keep.txt", "skip.txt"}),
        ("--sizes", "+1", set()),
        ("--exclude", "*skip*", {"keep.txt"}),
        ("--include", "*keep*", {"keep.txt"}),
    ],
)
def test_unprefixed_transfer_filters(subcommand, case, temp_file_tree, capsys):
    option, value, expected = case
    src = temp_file_tree({"keep.txt": "keep", "skip.txt": "skip"})
    dest = temp_file_tree({})

    lb([subcommand, "--simulate", src + os.sep, dest, option, value])

    assert _simulated_source_names(capsys.readouterr().out) == expected


@pytest.mark.parametrize("subcommand", ["merge-mv", "merge-cp"])
def test_unprefixed_transfer_limit(subcommand, temp_file_tree, capsys):
    src = temp_file_tree({"keep.txt": "keep", "skip.txt": "skip"})
    dest = temp_file_tree({})

    with pytest.raises(SystemExit) as exc_info:
        lb([subcommand, "--simulate", "-v", src + os.sep, dest, "--limit", "1"])

    assert exc_info.value.code == 124
    assert len(_simulated_source_names(capsys.readouterr().out)) == 1
