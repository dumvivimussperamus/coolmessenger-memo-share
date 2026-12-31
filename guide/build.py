import base64,json
from pathlib import Path
"""pc와 webapp의 코드를 안내 HTML 한 장으로 묶는다. 실행: python guide/build.py"""
G=Path(__file__).resolve().parent;S=G.parent;P=S/'pc';W=S/'webapp'
order=[('README.txt','짧은 설명'),('setup.cmd','처음 여는 파일. 바탕화면 바로가기를 만듭니다.'),('setup_shortcut.py','setup.cmd가 부르는 코드'),('options.json','위에서 고른 값'),('app.py','프로그램의 시작')]
notes={'server':'내 PC에서만 열리는 화면 서버','extractor':'쪽지에서 날짜와 부탁 고르기','completion':'보낸 쪽지로 완료 여부 판단하기','drive_sync':'Google Drive API: 쪽지와 첨부파일 저장','task_sync':'Google Tasks API와 Calendar API: 할 일, 목록, 알림','sync':'켜 둔 기능을 5분마다 실행','google_calendar':'Google 로그인과 Calendar API','google_api':'Google API 요청 공통 부분','storage':'기록과 로그인 정보 보관','config':'설정과 쪽지 파일 찾기','autostart':'바로가기와 자동 실행','updater':'버전 표시','version':'버전 번호','__init__':''}
for n in ('extractor','completion','drive_sync','task_sync','google_calendar','google_api','sync','server','storage','config','autostart','updater','version','__init__'):order.append((f'coolmemo_app/{n}.py',notes[n]))
for n,t in (('index.html','PC 화면'),('app.js','공통 화면 동작과 일정 등록'),('tasks.js','할 일 화면'),('sync.js','저장과 알림 화면'),('layout.js','칸 움직이기와 글씨 크기'),('styles.css','색상과 모양')):order.append((f'static/{n}',t))
pc={n:(P/n).read_text(encoding='utf-8').replace('\r\n','\n') for n,_ in order if n!='options.json'}
have={p.relative_to(P).as_posix() for p in P.rglob('*') if p.is_file() and 'tests' not in p.parts and '__pycache__' not in p.parts and 'data' not in p.parts}
assert have-{'packaging/app.ico'}==set(pc),have^set(pc)
data={'order':order,'pc':pc,'bin':{'packaging/app.ico':base64.b64encode((P/'packaging/app.ico').read_bytes()).decode()},
 'web':{'코드.gs':(W/'코드.gs').read_text(encoding='utf-8'),'index.html':(W/'index.html').read_text(encoding='utf-8'),'appsscript.json':(W/'appsscript.json').read_text(encoding='utf-8')}}
t=(G/'template.html').read_text(encoding='utf-8')
j=json.dumps(data,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c')
for k,v in (('@@DATA@@',j),('@@PROMPTS@@',(G/'prompts.js').read_text(encoding='utf-8')),('@@APP@@',(G/'app.js').read_text(encoding='utf-8'))):
    assert t.count(k)==1;t=t.replace(k,v)
out=S/'메모일정함_설치안내.html';out.write_text(t,encoding='utf-8');print(out.stat().st_size)
