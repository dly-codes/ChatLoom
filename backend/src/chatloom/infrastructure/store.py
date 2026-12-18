"""已停用的首阶段镜像实验，仅保留旧数据兼容性测试；当前产品运行时不得使用。"""
import hashlib,json,sqlite3,time,uuid,threading
from contextlib import contextmanager
from pathlib import Path
from chatloom.domain.models import Conversation,Message


from chatloom.domain.identity import stable_id

class Store:
    def __init__(self,root):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True)
        self._schema_lock=threading.RLock()
        self._message_databases=set()
        with self.app() as c:
            c.execute('PRAGMA journal_mode=WAL')
            c.executescript('''
            CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY,applied REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY,data TEXT NOT NULL,descriptor TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sync_jobs(id TEXT PRIMARY KEY,account_id TEXT NOT NULL,status TEXT NOT NULL,progress TEXT NOT NULL,error TEXT,created REAL NOT NULL,updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,account_id TEXT,kind TEXT NOT NULL,payload TEXT NOT NULL,created REAL NOT NULL);
            INSERT OR IGNORE INTO schema_migrations VALUES(1,strftime('%s','now'));
            UPDATE sync_jobs SET status='interrupted',error='上次程序退出，同步中断；已落盘消息保留，可重新同步' WHERE status IN ('queued','running');
            ''')
    @contextmanager
    def connect(self,path):
        c=sqlite3.connect(path,timeout=20);c.row_factory=sqlite3.Row
        # 超时由连接参数统一设置；普通连接不执行变更日志模式的语句。
        try:
            with c:yield c
        finally:c.close()
    def app(self):return self.connect(self.root/'app.sqlite')
    def messages(self,account_id):
        self.account(account_id)
        folder=self.root/'accounts'/str(uuid.UUID(account_id));folder.mkdir(parents=True,exist_ok=True)
        path=folder/'messages.sqlite'
        with self._schema_lock:
            if account_id not in self._message_databases:
                with self.connect(path) as c:
                    table=c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone()
                    version=c.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] if table else None
                    if version is not None and version>1:raise ValueError('消息数据库版本较新，请升级客户端后读取')
                    if version!=1:
                        c.execute('PRAGMA journal_mode=WAL')
                        c.executescript('''
                        CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY,applied REAL NOT NULL);
                        CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY,native_id TEXT UNIQUE NOT NULL,pinned INTEGER NOT NULL,order_value INTEGER NOT NULL,data TEXT NOT NULL);
                        CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY,conversation_id TEXT NOT NULL,sent_at INTEGER NOT NULL,sequence INTEGER NOT NULL,content_hash TEXT NOT NULL,revision INTEGER NOT NULL,data TEXT NOT NULL);
                        CREATE INDEX IF NOT EXISTS messages_chat ON messages(conversation_id,sequence DESC,id DESC);
                        CREATE TABLE IF NOT EXISTS revisions(message_id TEXT NOT NULL,revision INTEGER NOT NULL,data TEXT NOT NULL,created REAL NOT NULL,PRIMARY KEY(message_id,revision));
                        CREATE TABLE IF NOT EXISTS checkpoints(native_id TEXT PRIMARY KEY,data TEXT NOT NULL);
                        CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT NOT NULL,payload TEXT NOT NULL,created REAL NOT NULL);
                        CREATE VIRTUAL TABLE IF NOT EXISTS message_search USING fts5(message_id UNINDEXED,text,tokenize='trigram');
                        INSERT OR IGNORE INTO schema_migrations VALUES(1,strftime('%s','now'));
                        ''')
                self._message_databases.add(account_id)
        return self.connect(folder/'messages.sqlite')
    def save_accounts(self,items):
        with self.app() as c:
            for item in items:c.execute('INSERT OR REPLACE INTO accounts VALUES(?,?,?)',(item['account']['id'],json.dumps(item['account'],ensure_ascii=False),json.dumps(item['descriptor'],ensure_ascii=False)))
    def accounts(self):
        with self.app() as c:return [json.loads(r[0]) for r in c.execute('SELECT data FROM accounts ORDER BY id')]
    def account(self,account_id,private=False):
        uuid.UUID(account_id)
        with self.app() as c:r=c.execute('SELECT data,descriptor FROM accounts WHERE id=?',(account_id,)).fetchone()
        if not r:raise KeyError('账号不存在，请先发现账号')
        return json.loads(r[1 if private else 0])
    def checkpoints(self,account_id):
        with self.messages(account_id) as c:return {r[0]:json.loads(r[1]) for r in c.execute('SELECT * FROM checkpoints')}
    def ingest(self,account_id,batch):
        with self.messages(account_id) as c:
            for chat in batch.get('conversations',[]):
                chat=Conversation.model_validate(chat).model_dump()
                if chat['account_id']!=account_id:raise ValueError('聊天账号不匹配')
                c.execute('INSERT OR REPLACE INTO conversations VALUES(?,?,?,?,?)',(chat['id'],chat['native_id'],int(chat['pinned']),chat['order_value'],json.dumps(chat,ensure_ascii=False)))
            for message in batch.get('messages',[]):
                message=Message.model_validate(message).model_dump()
                known=c.execute('SELECT native_id FROM conversations WHERE id=?',(message['conversation_id'],)).fetchone()
                if not known or known['native_id']!=message['locator']['native_conversation']:raise ValueError('消息来源与聊天身份不匹配')
                if message['account_id']!=account_id:raise ValueError('消息账号不匹配')
                data=json.dumps(message,ensure_ascii=False,sort_keys=True);digest=hashlib.sha256(data.encode()).hexdigest()
                old=c.execute('SELECT revision,content_hash FROM messages WHERE id=?',(message['id'],)).fetchone()
                if old and old['content_hash']==digest:continue
                rev=old['revision']+1 if old else 1
                c.execute('INSERT OR REPLACE INTO messages VALUES(?,?,?,?,?,?,?)',(message['id'],message['conversation_id'],message['sent_at'],message['sequence'],digest,rev,data))
                c.execute('INSERT INTO revisions VALUES(?,?,?,?)',(message['id'],rev,data,time.time()))
                c.execute('DELETE FROM message_search WHERE message_id=?',(message['id'],))
                c.execute('INSERT INTO message_search VALUES(?,?)',(message['id'],message['text']))
            if batch.get('checkpoint'):
                cp=batch['checkpoint'];c.execute('INSERT OR REPLACE INTO checkpoints VALUES(?,?)',(cp['native_id'],json.dumps(cp)))
            c.execute('INSERT INTO outbox(kind,payload,created) VALUES(?,?,?)',('messages.imported',json.dumps({'count':len(batch.get('messages',[]))}),time.time()))
    def conversations(self,account_id):
        with self.messages(account_id) as c:return [json.loads(r[0]) for r in c.execute('SELECT data FROM conversations ORDER BY pinned DESC,order_value DESC,id')]
    def query(self,account_id,conversation_id=None,query='',before=None,limit=50):
        conditions=[];args=[]
        if conversation_id:conditions.append('m.conversation_id=?');args.append(conversation_id)
        if query:
            if len(query)>=3:
                conditions.append('m.id IN (SELECT message_id FROM message_search WHERE text MATCH ?)');args.append(chr(34)+query.replace(chr(34),chr(34)*2)+chr(34))
            else:
                conditions.append("instr(lower(json_extract(m.data,'$.text')),lower(?))>0");args.append(query)
        if before:
            anchor=self.message(account_id,before)
            if conversation_id and anchor['conversation_id']!=conversation_id:raise ValueError('分页游标不属于当前聊天')
            conditions.append('(m.sequence<? OR (m.sequence=? AND m.id<?))');args.extend([anchor['sequence'],anchor['sequence'],anchor['id']])
        where=' WHERE '+' AND '.join(conditions) if conditions else ''
        with self.messages(account_id) as c:rows=c.execute('SELECT m.data FROM messages m'+where+' ORDER BY m.sequence DESC,m.id DESC LIMIT ?',(*args,limit+1)).fetchall()
        values=[json.loads(r[0]) for r in rows[:limit]]
        return {'items':values,'has_more':len(rows)>limit,'next_cursor':values[-1]['id'] if len(rows)>limit and values else None}
    def message(self,account_id,message_id):
        with self.messages(account_id) as c:r=c.execute('SELECT data FROM messages WHERE id=?',(message_id,)).fetchone()
        if not r:raise KeyError('标准消息不存在或不属于当前账号')
        return json.loads(r[0])
    def context(self,account_id,message_id):
        anchor=self.message(account_id,message_id)
        with self.messages(account_id) as c:
            older=c.execute('SELECT data FROM messages WHERE conversation_id=? AND (sequence<? OR (sequence=? AND id<=?)) ORDER BY sequence DESC,id DESC LIMIT 21',(anchor['conversation_id'],anchor['sequence'],anchor['sequence'],message_id)).fetchall()
            newer=c.execute('SELECT data FROM messages WHERE conversation_id=? AND (sequence>? OR (sequence=? AND id>?)) ORDER BY sequence,id LIMIT 20',(anchor['conversation_id'],anchor['sequence'],anchor['sequence'],message_id)).fetchall()
        items=[json.loads(r[0]) for r in older+newer];items.sort(key=lambda m:(m['sequence'],m['id']))
        return {'anchor':message_id,'conversation_id':anchor['conversation_id'],'items':items}
    def event(self,kind,payload,account_id=None):
        with self.app() as c:
            cur=c.execute('INSERT INTO events(account_id,kind,payload,created) VALUES(?,?,?,?)',(account_id,kind,json.dumps(payload,ensure_ascii=False),time.time()));return cur.lastrowid
    def events(self,after):
        with self.app() as c:return [{'event_id':r['id'],'account_id':r['account_id'],'event_type':r['kind'],'payload':json.loads(r['payload'])} for r in c.execute('SELECT * FROM events WHERE id>? ORDER BY id LIMIT 100',(after,))]
    def job(self,job_id):
        with self.app() as c:r=c.execute('SELECT * FROM sync_jobs WHERE id=?',(job_id,)).fetchone()
        if not r:raise KeyError('同步任务不存在')
        return {**dict(r),'progress':json.loads(r['progress'])}

    def latest_job(self,account_id):
        self.account(account_id)
        with self.app() as c:r=c.execute('SELECT id FROM sync_jobs WHERE account_id=? ORDER BY created DESC LIMIT 1',(account_id,)).fetchone()
        return self.job(r[0]) if r else None
