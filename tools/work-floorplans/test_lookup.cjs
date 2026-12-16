// Optional offline SQL test with PGlite. No production connection.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { PGlite } = require(path.resolve(process.argv[2]))
const db = new PGlite()
async function run() {
  const sql = fs.readFileSync(path.join(__dirname,'lookup.sql'),'utf8')
  const params = { dong: '101', ho: '201', roads: ['서울 강서구 가상로 1'], lots: [], provinces: ['서울'], district: '강서구', apartment:'가상단지' }
  const adapted = sql.replace(/%\((\w+)\)s/g, (_,k)=>'$'+(Object.keys(params).indexOf(k)+1))
  await db.exec("create table cases(id int,smb_folder_path text,building_name text,road_addr text,road_address_normalized jsonb,jibun_addr text,sido text,sigungu text,dong text,ho text,deleted_at date,status text);create table files(id int,case_id int,local_path text,size_bytes int default 1,last_seen_at date default now(),storage_scope text default 'case_folder',deleted_at date,missing_at date,pixel_width int,pixel_height int)")
  await db.query("insert into cases(id,road_addr,status,dong,ho) select i,$1,case when i=2 then 'canceled' else 'done' end,'101동','201호' from generate_series(1,4) i",[params.roads[0]])
  await db.exec("update cases set deleted_at=now() where id=3; update cases set road_addr='서울 중구 가상로 1' where id=4;insert into files(id,case_id,local_path) select i,i,normalize('a/준공도면.JPG',NFD) from generate_series(1,4) i; insert into files(id,case_id,local_path) values (5,1,'a/변경전-모형.jpg'),(6,1,'a/변경후-모형.jpg'),(7,1,'a/준공도면.jpg'),(8,1,'a/준공도면.jpg'),(9,1,'a/준공도면.jpg'),(10,1,'a/준공도면.jpg'),(11,1,'a/준공도면.jpg');update files set storage_scope='legacy' where id=7;update files set missing_at=now() where id=8;update files set size_bytes=0 where id=9;update files set pixel_width=0 where id=10;update files set deleted_at=now() where id=11")
  const results=async()=> (await db.query(adapted,Object.values(params))).rows.map(r=>r.file_id)
  assert.deepEqual(await results(),[1,5])
  const audit = fs.readFileSync(path.join(__dirname,'duplicate_audit.py'),'utf8')
    .split('"""')[3].replace('%s','$1')
  assert.equal((await db.query(audit,[100])).rows.length,5)
  assert.equal((await db.query(audit,[null])).rows.length,5)
  await db.exec("update files set missing_at=now()")
  assert.deepEqual(await results(),[null])
  console.log('SQL checks passed')
}
run().catch(e=>{console.error(e); process.exitCode=1}).finally(()=>db.close())
