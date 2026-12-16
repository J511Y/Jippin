// Optional offline SQL test with PGlite. No production connection.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { PGlite } = require(path.resolve(process.argv[2]))
const db = new PGlite()
async function run() {
  const sql = fs.readFileSync(path.join(__dirname,'lookup.sql'),'utf8')
  const params = { dong: '101', ho: '201', line:'01', roads: ['서울 강서구 가상로 1'], lots: [] }
  const adapted = sql.replace(/%\((\w+)\)s/g, (_,k)=>'$'+(Object.keys(params).indexOf(k)+1))
  await db.exec("create table services(case_id int,service_type text,status text,deleted_at date);insert into services select i,'permit','done',null from generate_series(1,4) i;create table cases(id int,smb_folder_path text,building_name text,road_addr text,road_address_normalized jsonb,jibun_addr text,sido text,sigungu text,dong text,ho text,deleted_at date,status text);create table files(id int,case_id int,local_path text,size_bytes int default 1,filesystem_modified_at timestamp default now(),last_seen_at date default now(),storage_scope text default 'case_folder',deleted_at date,missing_at date,pixel_width int,pixel_height int)")
  await db.query("insert into cases(id,road_addr,status,dong,ho) select i,$1,case when i=2 then 'canceled' else 'done' end,'101동','201호' from generate_series(1,4) i",[params.roads[0]])
  await db.exec("update cases set deleted_at=now() where id=3; update cases set road_addr='서울 중구 가상로 1' where id=4;insert into files(id,case_id,local_path) select i,i,normalize('a/준공도면.JPG',NFD) from generate_series(1,4) i; insert into files(id,case_id,local_path) values (5,1,'a/변경전-모형.jpg'),(6,1,'a/변경후-모형.jpg'),(7,1,'a/준공도면.jpg'),(8,1,'a/준공도면.jpg'),(9,1,'a/준공도면.jpg'),(10,1,'a/준공도면.jpg'),(11,1,'a/준공도면.jpg');update files set storage_scope='legacy' where id=7;update files set missing_at=now() where id=8;update files set size_bytes=0 where id=9;update files set pixel_width=0 where id=10;update files set deleted_at=now() where id=11")
  const candidates=async()=> (await db.query(adapted,Object.values(params))).rows
  const results=async()=> (await candidates()).filter(r=>r.file_id===null || r.usable).map(r=>r.file_id)
  assert.deepEqual((await candidates()).filter(r=>!r.usable).map(r=>r.file_id),[9,10])
  assert.deepEqual(await results(),[1])
  await db.exec("update services set status='in_progress'")
  assert.deepEqual(await results(),[])
  await db.exec("update services set status='done'")
  const audit = fs.readFileSync(path.join(__dirname,'duplicate_audit.py'),'utf8')
    .split('"""')[3].replace('%s','$1')
  assert.equal((await db.query(audit,[100])).rows.length,5)
  assert.equal((await db.query(audit,[null])).rows.length,5)
  await db.exec("update files set missing_at=now()")
  assert.deepEqual(await results(),[null])
  // More than a page of other roads at the same apartment must not hide the exact home.
  await db.exec("insert into cases(id,road_addr,status,sido,sigungu,building_name) select i,'서울 강서구 다른로 2','done','서울','강서구','가상단지' from generate_series(100,399) i;insert into services select i,'permit','done',null from generate_series(100,399) i;insert into files(id,case_id,local_path) select i,i,'a/준공도면.jpg' from generate_series(100,399) i")
  const crowded = await results()
  assert.deepEqual(crowded,[null])
  await db.exec("update files set missing_at=null where id=1")
  assert.equal((await results())[0],1)
  await db.exec("update cases set road_addr='서울 강서구 가상로 1',dong='102동',ho='301호' where id>=100")
  assert.deepEqual(await results(),[1])
  await db.exec("update cases set dong='101동',ho='303호' where id>=100")
  assert.deepEqual(await results(),[1])
  await db.exec("update cases set dong='제0101동',ho='1301호' where id=101")
  assert.deepEqual(await results(),[1,101])
  params.ho=null
  assert.deepEqual((await results()).sort((a,b)=>a-b),[1,101])
  params.line='02'
  assert.deepEqual(await results(),[])
  params.line='03'
  assert.equal((await results()).length,257)
  console.log('SQL checks passed')
}
run().catch(e=>{console.error(e); process.exitCode=1}).finally(()=>db.close())
