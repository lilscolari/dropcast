"""Move a project's data to another computer: compress, check, restore.

It packs only what git does NOT carry (files covered by .gitignore, such as data/).
Rebuildable folders (node_modules, .venv, __pycache__, dist) are left out. If the
folder isn't a git repo, it packs everything except those.

Old computer:
    python pack_data.py pack  --to E:\\transfer                  # packs the folder this script is in
    python pack_data.py check --to E:\\transfer                  # re-reads the drive, compares with the originals
New computer:
    python pack_data.py unpack --from E:\\transfer\\dropcast-data # restores into the folder this script is in

Any other folder: add  --project "C:\\path\\to\\folder"
Keys (.env, *key*.txt) are skipped unless you add  --with-secrets
Skip more files:  --skip "*.duckdb" --skip "raw/old/*"

Every file is read back from the drive, decompressed and compared (SHA-256) before it
counts as packed. The originals are never changed. Safe to stop and run again.
Python 3.8+, no packages needed.
"""
import argparse, concurrent.futures as cf, fnmatch, hashlib, json, lzma, os, shutil, subprocess, sys, time

JUNK = {"node_modules", ".venv", "venv", "__pycache__", "dist", ".git", ".next", ".pytest_cache", ".ipynb_checkpoints"}
STORE = (".gz", ".xz", ".zip", ".7z", ".rar", ".parquet", ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mp3", ".npz")
SECRET = (".env", ".env.*", "*key*.txt", "*cookies*.pkl")
CHUNK = 1 << 20
HERE = os.path.dirname(os.path.abspath(__file__))


def lp(p):
    """Windows: allow paths longer than 260 characters."""
    p = os.path.abspath(p)
    return "\\\\?\\" + p if os.name == "nt" and not p.startswith("\\\\") else p


def is_secret(rel):
    b = rel.rsplit("/", 1)[-1].lower()
    return b != ".env.example" and any(fnmatch.fnmatch(b, s) for s in SECRET)


def list_files(root):
    """Relative paths (with /) of the files git doesn't carry, or of all files if it's not a repo."""
    if os.path.exists(os.path.join(root, ".git")):
        r = subprocess.run(["git", "-C", root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if r.returncode:
            sys.exit("git failed: " + r.stderr.decode(errors="replace"))
        rels = [x.decode("utf-8") for x in r.stdout.split(b"\0") if x]
    else:
        rels, errs = [], []
        for d, dirs, files in os.walk(root, onerror=errs.append):
            dirs[:] = [x for x in dirs if x not in JUNK]
            rels += [os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/") for f in files]
        if errs:
            sys.exit(f"Could not read a folder, so nothing was packed: {errs[0]}")
    keep = []
    for r in sorted(rels):
        full = os.path.join(root, *r.split("/"))
        if JUNK & set(r.split("/")) or not os.path.isfile(lp(full)):
            continue
        keep.append(r)
    return keep


def choose(root, a):
    files, secrets, skipped = [], [], []
    for r in list_files(root):
        if any(fnmatch.fnmatch(r, s) or fnmatch.fnmatch(r.rsplit("/", 1)[-1], s) for s in a.skip):
            skipped.append(r)
        elif is_secret(r) and not a.with_secrets:
            secrets.append(r)
        else:
            files.append(r)
    return files, secrets, skipped


def opener(path, xz):
    return lzma.open(lp(path), "rb") if xz else open(lp(path), "rb")


def sha(path, xz=False):
    h = hashlib.sha256()
    with opener(path, xz) as f:
        for b in iter(lambda: f.read(CHUNK), b""):
            h.update(b)
    return h.hexdigest()


def pack_one(root, dest, rel):
    src = os.path.join(root, *rel.split("/"))
    xz = not rel.lower().endswith(STORE)
    out = os.path.join(dest, "files", *rel.split("/")) + (".xz" if xz else "")
    tmp = out + ".part"
    os.makedirs(lp(os.path.dirname(out)), exist_ok=True)
    st = os.stat(lp(src))
    h, n = hashlib.sha256(), 0
    try:
        with open(lp(src), "rb") as f, open(lp(tmp), "wb") as raw:
            o = lzma.LZMAFile(raw, "wb", preset=6) if xz else raw
            for b in iter(lambda: f.read(CHUNK), b""):
                h.update(b); n += len(b); o.write(b)
            if xz:
                o.close()
            raw.flush(); os.fsync(raw.fileno())
        now = os.stat(lp(src))
        if (now.st_size, now.st_mtime_ns) != (st.st_size, st.st_mtime_ns) or n != st.st_size:
            raise RuntimeError("changed while it was being packed (is a background job running?)")
        if sha(tmp, xz) != h.hexdigest():
            raise RuntimeError("the copy on the drive does not match the original")
        os.replace(lp(tmp), lp(out))
    except BaseException:
        if os.path.exists(lp(tmp)):
            os.remove(lp(tmp))
        raise
    return {"path": rel, "size": n, "mtime_ns": st.st_mtime_ns, "sha256": h.hexdigest(), "xz": xz,
            "packed": os.path.getsize(lp(out))}


def packed_path(folder, e):
    return os.path.join(folder, "files", *e["path"].split("/")) + (".xz" if e["xz"] else "")


def check_one(folder, e, root):
    try:
        if sha(packed_path(folder, e), e["xz"]) != e["sha256"]:
            return "damaged on the drive"
        if root and sha(os.path.join(root, *e["path"].split("/"))) != e["sha256"]:
            return "the original has changed since it was packed (run pack again)"
    except (OSError, EOFError, lzma.LZMAError) as x:
        return f"can't be read: {x}"


def unpack_one(folder, e, root, overwrite):
    out = os.path.join(root, *e["path"].split("/"))
    if os.path.exists(lp(out)):
        if sha(out) == e["sha256"]:
            return "same"
        if not overwrite:
            return "DIFFERENT file already there, left alone"
    os.makedirs(lp(os.path.dirname(out)), exist_ok=True)
    tmp = out + ".part"
    h = hashlib.sha256()
    try:
        with opener(packed_path(folder, e), e["xz"]) as f, open(lp(tmp), "wb") as o:
            for b in iter(lambda: f.read(CHUNK), b""):
                h.update(b); o.write(b)
        if h.hexdigest() != e["sha256"]:
            raise RuntimeError("damaged")
        os.utime(lp(tmp), ns=(e["mtime_ns"], e["mtime_ns"]))
        os.replace(lp(tmp), lp(out))
    except Exception as x:
        if os.path.exists(lp(tmp)):
            os.remove(lp(tmp))
        return f"FAILED: {x}"
    return "restored"


def gb(n):
    return f"{n / 1e9:.2f} GB" if n >= 1e8 else f"{n / 1e6:.1f} MB"


def run(fn, jobs, sizes, workers, on_done):
    """Run jobs in parallel and show progress. on_done(key, result, error). Biggest files first."""
    total, done, t0, last = sum(sizes.values()) or 1, 0, time.time(), 0
    with cf.ProcessPoolExecutor(workers) as ex:
        futs = {ex.submit(fn, *jobs[k]): k for k in sorted(jobs, key=lambda k: -sizes[k])}
        try:
            for i, f in enumerate(cf.as_completed(futs), 1):
                k = futs[f]
                err = f.exception()
                on_done(k, None if err else f.result(), err)
                done += sizes[k]
                if time.time() - last > 2 or i == len(futs):
                    last = time.time()
                    left = (last - t0) / max(done, 1) * (total - done)
                    print(f"\r  {i}/{len(futs)} files, {gb(done)} of {gb(total)}, about {left / 60:.0f} min left   ",
                          end="", flush=True)
        except BaseException:
            for f in futs:
                f.cancel()
            raise
    if jobs:
        print()


def load_manifest(folder):
    p = os.path.join(folder, "manifest.json")
    if not os.path.exists(p):
        sys.exit(f"No finished pack in {folder} (manifest.json is missing). Run pack until it says DONE.")
    with open(p, encoding="utf-8") as f:
        m = json.load(f)
    for e in m["files"]:
        if os.path.isabs(e["path"]) or ".." in e["path"].split("/") or ":" in e["path"]:
            sys.exit(f"Unsafe path in the manifest: {e['path']}")
    return m


def report(problems, good):
    if problems:
        print(f"\nPROBLEMS with {len(problems)} file(s):")
        for r, p in problems[:30]:
            print(f"  {r}: {p}")
        sys.exit(1)
    print(good)


def cmd_pack(a):
    root = os.path.abspath(a.project)
    dest = os.path.join(a.to, os.path.basename(root))
    if os.path.abspath(dest).startswith(root + os.sep):
        sys.exit("--to can't be inside the project folder.")
    files, secrets, skipped = choose(root, a)
    if not files:
        sys.exit("Nothing to pack.")
    os.makedirs(lp(dest), exist_ok=True)
    journal, manifest = os.path.join(dest, "progress.jsonl"), os.path.join(dest, "manifest.json")
    done = {}
    if os.path.exists(journal):
        with open(journal, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line); done[e["path"]] = e
                except ValueError:
                    pass  # half-written last line after a stop
    jobs, sizes = {}, {}
    for r in files:
        st, e = os.stat(lp(os.path.join(root, *r.split("/")))), done.get(r)
        if e and (e["size"], e["mtime_ns"]) == (st.st_size, st.st_mtime_ns) and \
                os.path.exists(lp(packed_path(dest, e))) and os.path.getsize(lp(packed_path(dest, e))) == e["packed"]:
            continue
        jobs[r], sizes[r] = (root, dest, r), st.st_size
    if os.path.exists(manifest):
        os.remove(manifest)
    print(f"Packing {len(files)} files from {root}\n     to {dest}")
    if len(jobs) < len(files):
        print(f"  {len(files) - len(jobs)} already packed earlier")
    problems = []
    with open(journal, "a", encoding="utf-8") as j:
        def on_done(k, e, err):
            if err:
                problems.append((k, str(err)))
                if getattr(err, "errno", None) == 28:
                    raise SystemExit("\nThe drive is full. Free some space and run the same command again.")
            else:
                done[k] = e
                j.write(json.dumps(e) + "\n"); j.flush()
        run(pack_one, jobs, sizes, a.workers, on_done)
    for title, lst in (("Skipped because they hold keys (add --with-secrets to include them)", secrets),
                       ("Skipped by --skip", skipped)):
        if lst:
            print(f"{title}:")
            for r in lst[:15]:
                print("  " + r)
            if len(lst) > 15:
                print(f"  ...and {len(lst) - 15} more")
    if problems:
        report(problems, "")
    entries = [done[r] for r in files]
    with open(manifest + ".part", "w", encoding="utf-8") as f:
        json.dump({"project": os.path.basename(root), "files": entries}, f)
    os.replace(manifest + ".part", manifest)
    if os.path.abspath(__file__) != os.path.abspath(os.path.join(a.to, "pack_data.py")):
        shutil.copyfile(os.path.abspath(__file__), os.path.join(a.to, "pack_data.py"))
    print(f"DONE. {len(entries)} files, {gb(sum(e['size'] for e in entries))} -> {gb(sum(e['packed'] for e in entries))}, "
          "each one read back and matched.")


def cmd_check(a):
    root = os.path.abspath(a.project)
    folder = os.path.join(a.to, os.path.basename(root))
    m = load_manifest(folder)
    have = {e["path"] for e in m["files"]}
    files, _, _ = choose(root, a)
    problems = [(r, "not in the pack (new since then?)") for r in files if r not in have]
    jobs = {e["path"]: (folder, e, root) for e in m["files"]}
    run(check_one, jobs, {e["path"]: e["size"] for e in m["files"]}, a.workers,
        lambda k, r, err: problems.append((k, r or str(err))) if (r or err) else None)
    report(problems, f"ALL GOOD. {len(have)} files on the drive decompress to exact copies of the originals.")


def cmd_unpack(a):
    root, m = os.path.abspath(a.project), load_manifest(a.source)
    if os.path.basename(root) != m["project"]:
        print(f"Note: this pack came from a folder called '{m['project']}'. Restoring into {root}")
    os.makedirs(root, exist_ok=True)
    need = sum(e["size"] for e in m["files"] if not os.path.exists(lp(os.path.join(root, *e["path"].split("/")))))
    if shutil.disk_usage(root).free < need:
        sys.exit(f"Not enough space: this needs {gb(need)}.")
    problems, n = [], {"same": 0, "restored": 0}

    def on_done(k, r, err):
        if err or r not in n:
            problems.append((k, str(err or r)))
        else:
            n[r] += 1
    run(unpack_one, {e["path"]: (a.source, e, root, a.overwrite) for e in m["files"]},
        {e["path"]: e["size"] for e in m["files"]}, a.workers, on_done)
    print(f"{n['restored']} restored, {n['same']} already there and identical.")
    report(problems, "ALL GOOD. Every file matches the old computer.")


def main():
    sys.stdout.reconfigure(errors="replace")  # odd characters in file names
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest="cmd", required=True)
    for name, fn in (("pack", cmd_pack), ("check", cmd_check), ("unpack", cmd_unpack)):
        q = s.add_parser(name)
        q.set_defaults(fn=fn)
        q.add_argument("--project", default=HERE)
        q.add_argument("--workers", type=int, default=max(1, min(12, (os.cpu_count() or 2) - 1)))
        if name == "unpack":
            q.add_argument("--from", dest="source", required=True)
            q.add_argument("--overwrite", action="store_true", help="replace files that differ")
        else:
            q.add_argument("--to", required=True)
            q.add_argument("--skip", action="append", default=[])
            q.add_argument("--with-secrets", action="store_true")
    a = p.parse_args()
    try:
        a.fn(a)
    except KeyboardInterrupt:
        sys.exit("\nStopped. Run the same command again to carry on.")


if __name__ == "__main__":
    main()
