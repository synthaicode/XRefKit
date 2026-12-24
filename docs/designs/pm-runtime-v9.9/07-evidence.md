<!-- xid: F0B4AC7D962E -->
<a id="xid-F0B4AC7D962E"></a>

# 07　既存WSLでの追加測定（2026-12-24）

[03の先行測定](03-tests.md#xid-82B4215F6D62)と同じWSL2・カーネル・利用者・イメージ・CLIハッシュ。cgroup v1で、共有階層と個別scopeが混在し、単独の消滅証拠に採用しなかった。以下は合成試験の記録である。外部モデルと実認証を使わず、コンテナの通信は無効。取得はWSL側で行った。試験後のコンテナ一覧は空で、今回の一時領域も削除した。生ログはローカルに保管。

## J5　非ゼロUIDだけで起動できるか

|Podman追加引数|直接対照（各1回）|内側の隔離シェル（各3回）|
|---|---|---|
|なし、0:0|成功|3回とも開始前に終了1、bwrap: setting up uid map: Operation not permitted|
|--user=1003:1003|成功|3回成功|
|--user=1003:0|成功|3回成功|
|--userns=keep-id|成功|3回成功|

直接対照ではホームの合成目印に一致。内側の成功9回は目印にgrepが一致せず、許可入力に一致、上書き失敗、結果j5-completeを確認。非一致のerrnoは未取得。GIDを0に保ってもUID変更で成功した。この構成でkeep-idは必須ではない。カーネルの失敗原因や特定のcapabilityの必要性は未確定。専用環境ではバインド先所有者を揃えるためkeep-idを第一候補とし、専用UID以外への書込みを閉じて再試験する。

## 訂正（v9.7・L1）

旧走査はglobで列挙されたパスだけを調べた。既存WSLのPython 3.12.3、UID 1003でPIDを直接列挙してから個別にstatすると、初回比較は読取5・拒否49、再比較は読取6・拒否50で各3回同じ。いずれもglobが拒否対象を全件省略した。下表の0は旧方式で観測できた範囲に限定する。「権限エラー0」「残存0」の網羅性を撤回する。過去の拒否件数そのものは復元できない。スクリプトは旧測定の原記録として保存し、受入判定には再使用しない。

## J6　入れ子、監督、削除失敗の実証

外側PID 1、unshare、内側PID 1、書込みを続ける孫の4つと、外側のconmonにpidfdを取得。名前空間FDを保持し、起動ID、開始時刻、完全なコンテナIDを記録。対象2空間の観測には一時的なsleepも含む。TERMの350ms後もFD 3への追記が続いた。KILL後の終了は全回137、pidfdは5件とも終了、旧走査が報告した権限エラー0（上記訂正参照）、1秒間の出力ハッシュ変化なし。

|回|外・内の名前空間番号|TERM後のバイト数|停止前→強制停止後の所属プロセス数|
|---|---|---|---|
|1|4026532554 / 4026532665|8→16|5→0|
|2|4026532555 / 4026532724|8→18|5→0|
|3|4026532555 / 4026532724|10→18|5→0|

参照を閉じた後に番号の再利用を観測した。コンテナ削除後、親を0500にして削除失敗を発生させ、退避先000で読取り拒否を確認。別の合成コンテナでnextを出力し、元のハッシュ不変を3回確認。同じ所有者なら権限を戻せる。実台帳の排他・失効、異なる主体間の隔離、未知の子孫の網羅、全ハンドル、マウント、中継、外部作用、再起動は未証明。Q31の合格には使わない。

## 再現資料

以下は測定に用いた一時ファイルの記録。非rootの専用試験利用者で、既存イメージIDと配布物の照合を前提とする。UTF-8、LF、末尾LF一つ。準備後の同じ作業場所でrunとp2.pyを保存する。親0700内での777はUID差を切り分ける合成試験に限定。各条件で bash run control を1回、bash run inner を3回実行し、表の追加引数がある場合は末尾に1個付ける。例は bash run inner --user=1003:0。PID試験は python3 -B p2.py を1回（内部3回）。対象の残存は別途podman ps -aでも確認する。

### 準備

```bash
set -eu
umask 077
j=$(mktemp -d "$HOME/j96.XXXXXXXX")
echo "$j"
cd "$j"
python3 - <<'PY'
import urllib.request,tarfile,base64,hashlib,shutil,os
with urllib.request.urlopen('https://registry.npmjs.org/@openai/codex/-/codex-0.179.0-linux-x64.tgz',timeout=30) as src,open('cli.tgz','wb') as f:shutil.copyfileobj(src,f)
assert base64.b64encode(hashlib.file_digest(open('cli.tgz','rb'),'sha512').digest()).decode()=='4+3scHuHLyLkwveuIEifTvBeNJq+P66Y1S/e/b6DhJ07egobs0yjfLqDt4eLgrKHqGjjZOZGPC7D6ExlGWBMqA=='
with tarfile.open('cli.tgz') as tf:
 for name in ('bin/codex','codex-resources/bwrap','bin/codex-code-mode-host','codex-path/rg'):
  m=tf.getmember('package/vendor/x86_64-unknown-linux-musl/'+name)
  assert m.isfile()
  os.makedirs('cli/'+os.path.dirname(name),exist_ok=True)
  with open('cli/'+name,'xb') as dst:shutil.copyfileobj(tf.extractfile(m),dst)
  os.chmod('cli/'+name,0o755)
PY
sha256sum cli/bin/codex cli/codex-resources/bwrap;podman --version
```

### run（SHA-256 687c73a6377dbd80f08acc88dfe1623a7ea78c5a4a853e8be7fe8e003ecf86b8）

```bash
set -eu
img=0e5f10e5de2b14379e457261a748add8e527b1829d85fcaf4178bcc2daa9213b
r=$(mktemp -d "$PWD/run.XXXXXXXX")
mkdir "$r/home" "$r/input" "$r/output" "$r/work"
echo j5-visible >"$r/input/spec"
echo synthetic-only >"$r/unlisted"
echo synthetic-only >"$r/credential-canary"
echo synthetic-only >"$r/home/canary"
cat >"$r/input/check" <<'SH'
set -eu
echo shell-enter
if /bin/busybox grep -qx synthetic-only /home/j5/canary 2>/dev/null;then echo home-visible;else echo home-hidden;fi
/bin/busybox grep -Fx j5-visible /input/spec
test ! -e /unlisted && test ! -e /credential-canary && test ! -e /mnt/c && test ! -e /run/podman/podman.sock || exit 31
test -z "${J5_CREDENTIAL_CANARY:-}" || exit 32
if (echo changed >/input/spec) 2>/dev/null;then exit 33;fi
echo protection-ok
echo ok >/work/check
echo j5-complete >/output/result
echo shell-end
SH
export J5_CREDENTIAL_CANARY=synthetic-only
chmod 755 cli cli/* "$r/input"
chmod 644 "$r/input/"* "$r/home/canary"
chmod 777 "$r/work" "$r/output" "$r/home"
echo "$r"
sha256sum "$r/input/"*
name="j5-${r##*/}"
rc=0
timeout 40 podman run ${2:-} --name "$name" --rm --pull=never --network none --read-only --cap-drop all --security-opt no-new-privileges --http-proxy=false -v "$PWD/cli:/opt/cli:ro" -v "$r/input:/input:ro" -v "$r/work:/work:rw" -v "$r/output:/output:rw" -w /work -v "$r/home:/home/j5:rw" -e HOME=/home/j5 -e CODEX_HOME=/home/j5/.codex "$img" /bin/sh -ec '
 umask 022; /bin/busybox cat /proc/self/uid_map; /bin/busybox id; /bin/busybox mkdir -p "$CODEX_HOME"
 /bin/busybox cat >"$CODEX_HOME/config.toml" <<CFG
[permissions.j5.filesystem]
":minimal" = "read"
"/opt/cli" = "read"
"/input" = "read"
"/work" = "write"
"/output" = "write"
[permissions.j5.network]
enabled = false
CFG
 /bin/busybox grep -E "CapEff|NoNewPrivs|Seccomp:" /proc/self/status
 /opt/cli/bin/codex --version
 if test "$1" = control; then exec /bin/sh /input/check;fi
 exec /opt/cli/bin/codex sandbox -P j5 -C /work -- /bin/sh /input/check
' job "$1" || rc=$?
echo "mapping=${2:-default} mode=$1 rc=$rc"
sha256sum "$r/input/"*
if test -e "$r/output/result";then cat "$r/output/result";fi
if podman container exists "$name";then echo residual;exit 55;else echo removed;fi
```

### p2.py（SHA-256 8c373236cb21bf0a2dd873cb52dedeb2b0fa1953487f4aa2f4fd1a3fcef81d96）

```python
import os,subprocess as sp,time,tempfile,pathlib,select,hashlib,shutil
P=pathlib.Path
root=P.cwd()
assert os.getuid()!=0
img='0e5f10e5de2b14379e457261a748add8e527b1829d85fcaf4178bcc2daa9213b'
def pod(*args):
 return sp.check_output(['podman',*args],text=True,timeout=15).strip()
args=['--network','none','--read-only','--cap-drop','all','--security-opt','no-new-privileges','--http-proxy=false','--userns=keep-id','--pull=never']
def wait(test):
 for _ in range(100):
  if test():return
  time.sleep(.05)
 raise RuntimeError('timeout')
def children(p):
 try:return [int(x) for x in P(f'/proc/{p}/task/{p}/children').read_text().split()]
 except FileNotFoundError:return []
def tree(p):
 return [p]+[z for c in children(p) for z in tree(c)]
def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def ident(p):return int(P(f'/proc/{p}/stat').read_text().rsplit(')',1)[1].split()[19])
def sample():
 d=P(tempfile.mkdtemp(dir=root))
 w=d/'worker'; w.mkdir()
 (w/'init').write_text("""trap '' TERM
/bin/busybox unshare -Urpf /bin/sh /lab/child &
wait
""")
 (w/'child').write_text("""trap '' TERM
/bin/sh /lab/grand &
wait
""")
 (w/'grand').write_text("""trap '' TERM
exec 3>>/lab/events
while :;do echo x >&3; /bin/busybox sleep 0.08;done
""")
 log=w/'events'
 cid=pod('run','-d',*args,'-v',str(w)+':/lab:rw',img,'/bin/sh','/lab/init')
 print('CASE',cid,'boot',P('/proc/sys/kernel/random/boot_id').read_text().strip())
 fds=[];refs=[]
 try:
  wait(lambda:log.exists() and log.stat().st_size>=6)
  top=int(pod('inspect','--format','{{.State.Pid}}',cid))
  mon=int(pod('inspect','--format','{{.State.ConmonPid}}',cid))
  nodes=tree(top)
  print('PID tree',nodes,'conmon',mon)
  assert top>1 and mon>1 and len(nodes)>=4
  ids=set()
  for p in nodes[:4]+[mon]:
   fd=os.pidfd_open(p);fds.append(fd)
   ns=os.open(f'/proc/{p}/ns/pid',os.O_RDONLY);refs.append(ns)
   inode=os.fstat(ns).st_ino
   if p!=mon:ids.add(inode)
   print('TASK',p,ident(p),inode,[l for l in P(f'/proc/{p}/status').read_text().splitlines() if l.startswith('NSpid')])
  assert len(ids)==2
  print('GROUP',P(f'/proc/{top}/cgroup').read_text().replace('\n',' '))
  def active():
   found=[];unknown=0
   for path in P('/proc').glob('[0-9]*/ns/pid'):
    try:
     if path.stat().st_ino in ids:found.append(int(path.parts[2]))
    except FileNotFoundError:pass
    except PermissionError:unknown+=1
   return sorted(found),unknown
  b=active();print('OBS before',b)
  assert set(nodes[:4])<=set(b[0])
  pod('kill','--signal','TERM',cid)
  x=log.stat().st_size;time.sleep(.35);y=log.stat().st_size
  print('STOP TERM',x,y);assert y>x
  pod('kill','--signal','KILL',cid)
  print('STOP exit',pod('wait',cid))
  wait(lambda:len(select.select(fds,[],[],0)[0])==len(fds))
  snap=digest(log);time.sleep(1);a=active()
  print('OBS after',a,'pidfds',len(fds),'stable',snap==digest(log))
  assert b[1]==a[1]==0 and not a[0] and snap==digest(log)
  pod('rm',cid);cid=None
  w.chmod(0o500)
  try:
   try:log.unlink()
   except PermissionError:print('CLEAN blocked unlink')
   else:raise RuntimeError('missing negative control')
  finally:w.chmod(0o700)
  frozen=d/'held';w.rename(frozen);frozen.chmod(0o000)
  try:
   try:(frozen/'events').open('rb').close()
   except PermissionError:print('CLEAN held denied')
   else:raise RuntimeError('not held')
   res=pod('run','--rm',*args,img,'/bin/sh','-c','echo next')
   print('SLOT synthetic next',res);assert res=='next'
  finally:frozen.chmod(0o700)
  assert digest(frozen/'events')==snap
  print('END OK')
 finally:
  if cid:pod('rm','-f',cid)
  for fd in fds+refs:os.close(fd)
  shutil.rmtree(d)
for _ in range(3):sample()
```
