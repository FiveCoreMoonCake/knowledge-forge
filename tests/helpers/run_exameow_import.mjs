// Runs Exameow v1.7.8's actual importParser.ts + dataCompat.ts (read-only from C:/workspace/exameow)
// against an exported .xlsx or .csv file and prints normalized parsed questions as JSON.
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { createRequire } from 'node:module'

const cachePkg = resolve(process.cwd(), '.cache/exameow_check/package.json')
const reqFromCache = createRequire(cachePkg)
const { JSDOM } = reqFromCache('jsdom')
const { createJiti } = reqFromCache('jiti')

const dom = new JSDOM('<!doctype html><html><body></body></html>')
globalThis.DOMParser = dom.window.DOMParser

const jiti = createJiti(cachePkg, {
  interopDefault: true,
  alias: {
    '@': 'C:/workspace/exameow/frontend/src',
    '@exameow/shared': 'C:/workspace/exameow/packages/shared/src/index.ts',
    'xlsx': reqFromCache.resolve('xlsx'),
  },
})

const importParser = await jiti.import('C:/workspace/exameow/frontend/src/utils/importParser.ts')
const dataCompat = await jiti.import('C:/workspace/exameow/frontend/src/utils/dataCompat.ts')

const filePath = process.argv[2]
if (!filePath) {
  console.error('Usage: node run_exameow_import.mjs <file.xlsx|file.csv>')
  process.exit(2)
}

if (filePath.toLowerCase().endsWith('.csv')) {
  const text = readFileSync(filePath, 'utf-8')
  const analysis = importParser.analyzeCSV(text)
  if (!analysis) {
    console.log(JSON.stringify({ ok: false, reason: 'analyzeCSV returned null' }))
    process.exit(0)
  }
  const rawQuestions = importParser.parseWithMapping(analysis, analysis.mapping, 'csv')
  const normalized = rawQuestions.map((q, i) => dataCompat.normalizeQuestion(q, `csv-${i + 1}`))
  console.log(JSON.stringify({
    ok: true,
    hasHeader: analysis.hasHeader,
    missing: analysis.missing,
    headers: analysis.headers,
    questions: normalized,
  }))
} else {
  const buf = readFileSync(filePath)
  const ab = buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength)
  const analysis = importParser.analyzeExcel(ab)
  if (!analysis) {
    console.log(JSON.stringify({ ok: false, reason: 'analyzeExcel returned null' }))
    process.exit(0)
  }
  // Emulate practice.ts::storeImportImages mapping row -> [{ id, col }]
  const storedByRow = new Map()
  let totalEmbeddedImages = 0
  if (analysis.imagesByRow) {
    for (const [row, entries] of analysis.imagesByRow.entries()) {
      const imgs = entries.map((e, idx) => {
        totalEmbeddedImages++
        return { id: `img_r${row}_${idx}_${e.name}`, col: e.col, size: e.blob.size, order: e.order }
      })
      if (imgs.length > 0) storedByRow.set(row, imgs)
    }
  }
  const rawQuestions = importParser.parseWithMapping(analysis, analysis.mapping, 'xlsx', storedByRow)
  const normalized = rawQuestions.map((q, i) => dataCompat.normalizeQuestion(q, `xlsx-${i + 1}`))
  console.log(JSON.stringify({
    ok: true,
    hasHeader: analysis.hasHeader,
    missing: analysis.missing,
    headers: analysis.headers,
    totalEmbeddedImages,
    questions: normalized,
  }))
}
