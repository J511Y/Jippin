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
  // Parcel numbers are delimited. A display label may follow the exact lot.
  const roads=params.roads
  params.roads=[]
  params.lots=['서울 강서구 가상동 101-1']
  await db.exec("update cases set jibun_addr='서울 강서구 가상동 101-1 가상 아파트' where id=1")
  assert.deepEqual(await results(),[1])
  for (const other of ['101','101-10','산101-1','10']) {
    params.lots=['서울 강서구 가상동 '+other]
    assert.deepEqual(await results(),[])
  }
  params.roads=roads
  params.lots=[]
  // Search and the background worker must include the same real raster exports.
  await db.exec("alter table services add column status_changed_at timestamp;update cases set smb_folder_path='sample' where id=1;insert into files(id,case_id,local_path) values (12,1,normalize('a/준공도면.JpEg',NFD)),(13,1,'a/준공도면.PNG'),(14,1,'a/준공도면.png.bak'),(15,1,'a/준공도면-수정.jpg'),(16,1,'a/준공도면.pdf'),(17,1,'a/준공도면.DWG')")
  const completed=fs.readFileSync(path.join(__dirname,'completed.sql'),'utf8')
  assert.deepEqual((await results()).sort((a,b)=>a-b),[1,12,13])
  assert.deepEqual((await db.query(completed)).rows.map(x=>x.file_id),[1,12,13])
  await db.exec("update files set missing_at=now() where id in(1,9,10,12,13)")
  assert.deepEqual((await candidates()).map(r=>[r.file_id,r.indexed,r.held_format]),[[null,true,true]])
  assert.equal((await db.query(completed)).rows.length,0)
  await db.exec("delete from files where id in(16,17);insert into files(id,case_id,local_path) values(18,1,'a/준공도면 .jpg')")
  assert.deepEqual((await candidates()).map(r=>[r.file_id,r.held_format]),[[null,true]])
  await db.exec("delete from files where id>=12;update files set missing_at=null where id in(1,9,10);alter table services drop column status_changed_at")
  await db.exec("update services set status='in_progress'")
  assert.deepEqual(await results(),[])
  await db.exec("update services set status='done'")
  const audit = fs.readFileSync(path.join(__dirname,'duplicate_audit.py'),'utf8')
    .split('"""')[3].replace('%s','$1')
  assert.equal((await db.query(audit,[100])).rows.length,4)
  assert.equal((await db.query(audit,[null])).rows.length,4)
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
  // Exercise the actual permit outbox query, including both sides of path collisions.
  const events = fs.readFileSync(path.join(__dirname,'events.sql'),'utf8').replace('{baseline}','$1')
  await db.exec(`
    create temporary table cases(id int, job_no int, smb_folder_path text, deleted_at date, status text);
    create temporary table services(id int, case_id int, service_type text, status text, deleted_at date);
    create temporary table portfolio_automation_deliveries(case_event_id int, case_id int, service_id int, status text);
    insert into cases select i,i,'//host/share/'||i,null,'done' from generate_series(1,26) i;
    insert into services select i,i,'permit','done',null from generate_series(1,26) i;
    insert into portfolio_automation_deliveries select i,i,i,case when i=23 then 'failed' else 'pending' end from generate_series(1,26) i;
    update cases set smb_folder_path='//HOST/share/한글/' where id=2;
    update cases set smb_folder_path=normalize(replace('//host/share/한글/sub', '/', chr(92)),NFD) where id=3;
    update cases set smb_folder_path='//host/share/한글/sub2' where id=4;
    update cases set smb_folder_path='//host/share/ABC' where id=5;
    update cases set smb_folder_path='//Host//SHARE/abc/' where id=6;
    update cases set smb_folder_path='//host/share/abc' where id=7;
    update cases set smb_folder_path='//host/share/8/other',deleted_at=now() where id=9;
    update cases set smb_folder_path='//host/share/11/a/b/c' where id=10;
    update cases set smb_folder_path='//host/share/12/part',status='canceled' where id=13;
    update cases set smb_folder_path='   ' where id=14;
    update cases set smb_folder_path=null where id=15;
    update cases set smb_folder_path='//host/share/../case' where id=16;
    update cases set smb_folder_path='///' where id=17;
    update services set service_type='other' where id=18;
    update services set status='in_progress' where id=19;
    update services set deleted_at=now() where id=20;
    update portfolio_automation_deliveries set service_id=18 where case_id=21;
    update cases set status='canceled' where id=22;
    update cases set smb_folder_path='//host/share/1010' where id=24;
    update cases set smb_folder_path='//host/share/101' where id=25;
    update cases set smb_folder_path='//host/share/101.1' where id=26;
    insert into portfolio_automation_deliveries values(27,23,23,'succeeded');
  `)
  const outbox=async baseline=>(await db.query(events,[baseline])).rows.map(x=>x.event)
  assert.deepEqual(await outbox(1),[27,26,25,24,23,8])
  assert.deepEqual(await outbox(25),[27,26])
  assert.deepEqual(await outbox(27),[])
  await db.exec("update cases set deleted_at=now() where id=3 or id=4 or id=7 or id=13")
  assert.deepEqual(await outbox(1),[27,26,25,24,23,12,8,2])
  console.log('SQL checks passed')
}
run().catch(e=>{console.error(e); process.exitCode=1}).finally(()=>db.close())
