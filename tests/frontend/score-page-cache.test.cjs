const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
test('opening a hidden cached score re-engraves it in page layout', async()=>{
 const source=fs.readFileSync('src/drumscribe/ui/static/core/score.js','utf8');
 const start=source.indexOf('export async function setScorePage(');
 const end=source.indexOf('\n// dark score',start);
 let open=false,renders=0;
 const element={style:{},classList:{toggle(){}},insertBefore(){}};
 const context={S:{score:{ready:true}},$:()=>element,icon:()=>'',placeScorePage(){},scoreOpen:()=>open,toggleScore(){open=true;},paneOpening(){},placeTabs(){},verovio:async()=>({}),renderScore(){renders++;}};
 vm.createContext(context);
 vm.runInContext(source.slice(start,end).replace('export ',''),context);
 await context.setScorePage(true);
 assert.equal(open,true);
 assert.equal(renders,1);
 assert.equal(context.S.scorePage,true);
});
