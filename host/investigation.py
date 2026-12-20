"""PM investigation worker. No shell, model, working-tree code execution or source writes."""
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from pm_dispatch import require

GIT = r'C:\Program Files\Git\cmd\git.exe'
LIMIT = 1024 * 1024
PATH = r'(?:README\.md|AGENTS\.md|pyproject\.toml|(?:docs|xrefkit|packages|tools|tests|integration)/(?:[\w-]+/)*[\w-][\w.-]*\.(?:py|md|html|toml))'
REQUEST = re.compile(
    r'(?:(?:新規案件として|別案件として)[、\s]*)?(?:調査担当Runnerで[、\s]*)?'
    r'(?P<paths>'+PATH+r'(?:[\s、,]+'+PATH+r'){0,11})\s*'
    r'(?:の(?:版と構造|変更有無と構造|構造と変更有無)|について版と構造|'
    r'で\s*(?P<symbol>[A-Za-z_]\w{0,79})\s*の出現箇所)を調査してください[。.]?')

def select(prompt):
    match = REQUEST.fullmatch(prompt.strip())
    if not match:
        return ()
    names = re.split(r'[\s、,]+', match['paths'])
    require(len(set(n.casefold() for n in names)) == len(names), '重複した対象')
    return tuple(names)

def git(repo, *args):
    env = {k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','TEMP','TMP')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='NUL', GIT_NO_LAZY_FETCH='1',
               GIT_OPTIONAL_LOCKS='0', GIT_ALLOW_PROTOCOL='none')
    return subprocess.check_output([GIT,'--no-pager','--literal-pathspecs','-C',str(repo),*args],
        stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=8, env=env,
        creationflags=subprocess.CREATE_NO_WINDOW)

def describe(name, raw, symbol):
    text = raw.decode('utf-8-sig')
    require('\0' not in text, 'binary input')
    symbols = []
    if name.endswith('.py'):
        for node in ast.parse(text).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                symbols.append([node.lineno, node.name])
                if isinstance(node, ast.ClassDef):
                    symbols.extend([f.lineno, node.name+'.'+f.name] for f in node.body
                                   if isinstance(f,(ast.FunctionDef,ast.AsyncFunctionDef)))
    else:
        for i,line in enumerate(text.splitlines(),1):
            if re.match(r'^(#{1,6} |[ \t]*<h[1-6]\b|\[.+\]$)',line,re.I):
                symbols.append([i,line.strip()[:100]])
    matches={}
    if symbol:
        token=re.compile(r'\b'+re.escape(symbol)+r'\b')
        locations=[i for i,line in enumerate(text.splitlines(),1) if token.search(line)]
        matches=dict(symbol=symbol,matched_lines=len(locations),line_numbers=locations[:120],
                     omitted_matches=max(0,len(locations)-120))
    return dict(**matches,lines=len(text.splitlines()),outline=symbols[:60],omitted=max(0,len(symbols)-60))

def sample(repo, head, name, symbol):
    entry=git(repo,'ls-tree','-z',head,'--',name)
    fields,_,found=entry.partition(b'\t')
    require(found==name.encode()+b'\0' and fields.startswith((b'100644 blob ',b'100755 blob ')),
            'HEADにある通常ファイルだけを指定してください')
    oid=fields.split()[2].decode('ascii')
    require(int(git(repo,'cat-file','-s',oid))<=LIMIT,'HEAD file too large')
    base=git(repo,'cat-file','blob',oid)
    path=repo/name
    require(path.resolve(strict=True)==path and path.is_file() and path.stat().st_nlink==1,
            'redirected or linked input')
    with path.open('rb') as stream:
        raw=stream.read(LIMIT+1)
    require(len(raw)<=LIMIT,'file too large')
    return dict(path=name,blob=oid,sha256=hashlib.sha256(raw).hexdigest(),
                comparison='identical' if base==raw else 'line-endings' if
                base.replace(b'\r\n',b'\n')==raw.replace(b'\r\n',b'\n') else 'different',
                **describe(name,raw,symbol))

def investigate(repo, assignment, prompt, check):
    names=select(prompt)
    require(names,'調査担当Runnerの対象外です。例「README.md の版と構造を調査してください」。その他の作業は担当割当が必要です')
    symbol=REQUEST.fullmatch(prompt.strip())['symbol']
    check()
    head=git(repo,'rev-parse','--verify','HEAD').decode().strip()
    require(re.fullmatch(r'[0-9a-f]{40,64}',head),'invalid revision')
    files=[]
    for name in names:
        check()
        files.append(sample(repo,head,name,symbol))
    check()
    for f in files:
        check()
        require(sample(repo,head,f['path'],symbol)==f,'調査中に版が変わりました')
    check()
    require(git(repo,'rev-parse','--verify','HEAD').decode().strip()==head,'調査中に版が変わりました')
    check()
    report=dict(runner='investigation',mode='read-only',revision=head,files=files,
                assignment=dict(assignment),
                request_sha256=hashlib.sha256(prompt.encode()).hexdigest())
    evidence=json.dumps(report,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
    return dict(report=report,sha256=hashlib.sha256(evidence).hexdigest())
