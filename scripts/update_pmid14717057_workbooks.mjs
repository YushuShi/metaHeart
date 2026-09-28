// Narrow workbook update using the Codex-provided Artifact Tool dependency.
// Run from an environment with @oai/artifact-tool, or set ARTIFACT_NODE_MODULES
// to the approved runtime's node_modules directory. Export goes to staging;
// preserve_pmid14717057_workbooks.py restores unchanged native package features.
import fs from 'node:fs/promises';
import path from 'node:path';
import {createRequire} from 'node:module';
import {pathToFileURL} from 'node:url';

const [root, staging, action = 'preview'] = process.argv.slice(2);
const require = createRequire(path.join(process.env.ARTIFACT_NODE_MODULES || process.cwd(), '_artifact_loader.cjs'));
const {FileBlob, SpreadsheetFile} = await import(pathToFileURL(require.resolve('@oai/artifact-tool')).href);
const audit = path.join(root, 'evidence-revisions/2026-09-28-pmid14717057-p-values');
const payload = JSON.parse(await fs.readFile(path.join(audit, 'workbook_payload.json'), 'utf8'));
await fs.mkdir(staging, {recursive:true});
const receipts = [];
for(const item of payload.workbooks) {
  const file = path.join(root, item.path);
  const original = path.join(staging, `original_${item.mode}.xlsx`);
  if(action === 'preview') await fs.copyFile(file, original);
  const wb = await SpreadsheetFile.importXlsx(await FileBlob.load(action === 'verify' ? file : original));
  const sheet = wb.worksheets.getItemAt(0);
  const index = item.rows.findIndex(row => row[0] === 'dihomo_gamma_linolenic_acid') + 2;
  const range = `A${Math.max(1,index-2)}:K${Math.min(item.new_row_count+1,index+2)}`;
  if(action === 'edit') {
    sheet.getRange(`A${item.new_row_count+1}:K${item.new_row_count+1}`).copyFrom(
      sheet.getRange(`A${item.old_row_count+1}:K${item.old_row_count+1}`), 'all');
    sheet.getRangeByIndexes(0,0,item.rows.length+1,item.headers.length).values = [item.headers,...item.rows];
    wb.recalculate();
  }
  const actual = sheet.getRangeByIndexes(0,0,item.rows.length+1,item.headers.length).values;
  if(action !== 'preview' && JSON.stringify(actual) !== JSON.stringify([item.headers,...item.rows])) {
    throw new Error(`Workbook values differ from saved calculation payload: ${item.path}`);
  }
  const table = await wb.inspect({kind:'table',range:`'${sheet.name}'!${range}`,include:'values,formulas',
      tableMaxRows:6,tableMaxCols:11,maxChars:3500});
  const errors = await wb.inspect({kind:'match',searchTerm:'#REF!|#DIV/0!|#VALUE!|#NAME\\?|#NUM!|#SPILL!|#CALC!',
      options:{useRegex:true,maxResults:20},maxChars:1500});
  const preview = await wb.render({sheetName:sheet.name,range,scale:1.5,format:'png'});
  await fs.writeFile(path.join(staging,`${action}_${item.mode}.png`),new Uint8Array(await preview.arrayBuffer()));
  if(action === 'edit') {
    const exported = await SpreadsheetFile.exportXlsx(wb);
    await exported.save(path.join(staging,`authored_${item.mode}.xlsx`));
  }
  receipts.push({path:item.path,action,checked_cells:actual.length*item.headers.length,range,
      table:table.ndjson,error_scan:errors.ndjson});
}
await fs.writeFile(path.join(audit,`workbook_${action}_verification.json`),JSON.stringify(receipts,null,2)+'\n');
console.log(`${action}: ${receipts.length} workbooks checked`);
