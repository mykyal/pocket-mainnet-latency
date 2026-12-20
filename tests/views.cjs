// Offline unit tests of the string renderers and CSV contents. No browser required.
const fs=require('node:fs'),assert=require('node:assert/strict'),vm=require('node:vm');
const html=fs.readFileSync(process.argv[2]||'build/PocketExplorer.html','utf8');
const raw=html.split('type="application/json">')[1].split('</script>')[0];
const js=html.split('<script>')[1].split('</script>')[0];
const nodes={dataset:{textContent:raw},nav:{},download:{},main:{},tip:{},provenance:{}};
const events={};
nodes.who={focus(){},scrollIntoView(){}};
const document={getElementById:name=>nodes[name],addEventListener:(key,fn)=>events[key]=fn};
const check=String.raw`
let tests=0;
function test(settings,count){
 Object.assign(state,settings);render();tests++;
 assert(!/undefined|NaN|Infinity|%%|£\{/.test(el('main').innerHTML));
 assert.equal(csv.length,count+1);
 assert(csv.every(row=>row.length===csv[0].length));
}
test({page:4},6);
assert.equal((el('main').innerHTML.match(/class="point"/g)||[]).length,31);
for(const compareAt of ids){
 test({page:4,compareAt},6);
 const chart=pairedView();
 for(const [i,s] of data.original.suppliers.entries()){
  const a=s.median[compareAt],b=data.warm.suppliers[i].median[compareAt];
  assert(a>b && chart.includes(fmt(a)+' → </em>'+fmt(b)+' ms'));
  assert(chart.includes(names[i]+' · '+fmt(100*(1-b/a))+'% lower'));
 }
}
for(const rows of Object.values(data.charts.europe))for(const row of rows)
 assert(Math.abs(row.absolute_ms-800/31)<1e-10);
test({page:1,source:'warm',supplier:2,k:0,weight:'inverse_mean'},12);
const panel=el('main').innerHTML.split('Which errors count most?')[1].split('</section>')[0];
for(const text of ['Frankfurt','London','54.4%','71.6%','25.8%','8.23%','15.45%'])assert(panel.includes(text));
for(const demo of [0,1])test({page:5,demo},2);
test({page:6},4);
for(const source of ['original','warm']){
 for(let round=0;round<=6;round++){
  test({page:0,source,round,mode:3},961);
  assert.equal((el('main').innerHTML.match(/data-pair=/g)||[]).length,961);
  assert.equal(csv.slice(1).filter(r=>r[4]==null).length,source==='warm'&&round===4?31:0);
  for(const r of csv.slice(1))assert.equal(r[5],csv.find(t=>t[2]===r[3]&&t[3]===r[2])[4]);
  if(source==='warm'&&round===1)assert.equal(csv.find(r=>r[2]==='mx-central-1'&&r[3]==='us-east-1')[4],55.956496);
 }
 const n=source==='warm'?4:3;
 for(let supplier=0;supplier<n;supplier++){
  for(const mode of [0,1,2])for(const zoom of [0,1,2,3,4])
   test({page:0,source,supplier,mode,zoom},31*n);
  for(const weight of Object.keys(data.warm.suppliers[0].models))
   for(const metric of ['mae','mape'])for(const blocked of (n===4?[0,1]:[0]))for(const k of [0,1,2])
    test({page:1,source,supplier,weight,metric,blocked,k},n*3);
 }
}
[4,4,31,4,93,4,31].forEach((n,story)=>{
 test({page:2,story},n);
 if(story===2){
  assert.equal((el('main').innerHTML.match(/data-step=/g)||[]).length,6);
  const steps=data.charts.waterfall, total=steps[5][2];
  assert(Math.abs(csv.slice(1).reduce((a,r)=>a+r[4],0)-total)<1e-8);
  assert(Math.abs(total-0.675)<0.0005);
  for(const [,a,b,i] of steps.slice(0,4))assert(Math.abs(b-a-data.example.gain_pp[i])<1e-9);
 }
});
test({page:3},21);
assert.equal((el('main').innerHTML.match(/data-event=/g)||[]).length,21);
for(const [j,[h,t,s,i,k]] of data.charts.points.entries()){
 events.click({target:{closest:()=>({dataset:{event:String(j)}})}});
 assert(csv.some(r=>r[0]===names[s]&&r[1]===regions[i].id&&r[2]===h&&r[3]===k&&r[4]===t));
}
test({who:'all',session:'all',region:'all',cut:'0'},4449);
test({who:'2',cut:'1000'},18);
test({who:'1'},0);
test({who:'3',region:'12',session:'4',cut:'0'},3);
console.log(tests,'view and export checks plus 21 request links passed');
`;
vm.runInNewContext(js+'\n'+check,{document,assert,console,events});

