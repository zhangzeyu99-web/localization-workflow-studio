import { expect, test, type Page, type Response } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

const baseURL = process.env.E2E_BASE_URL ?? `http://127.0.0.1:${process.env.LWS_E2E_FRONTEND_PORT ?? '15173'}`
const sourceWorkbook = process.env.E2E_SOURCE_WORKBOOK ?? path.resolve('..', 'examples', 'synthetic-language.xlsx')
const fileName = (value: string) => path.basename(value.replace(/\\/g, '/'))
const fileStem = (value: string) => fileName(value).replace(/\.[^.]+$/, '')
const inlineStatus = (page: any, text: string) => page.locator('.inline-status', { hasText: text })
const selectWizardStep = async (page: any, step: number, scope?: string) => {
  const root = scope ? page.locator(scope) : page
  await root.getByTestId('step-menu-toggle').click()
  await root.getByTestId(`step-${step}`).click()
}
const queueJob = (id: string, lane: 'language_table' | 'quick_announcement') => ({
  job_id: id, project_id: `queue-fixture-${id}`, project_name: `隔离验收 · ${id}`,
  lane, target_id: `run-${id}`, translation_task_id: `task-${id}`,
  job_kind: 'translation', status: 'running', operator_name: '流程验收',
  queued_at: '2026-09-30T00:00:00Z', started_at: '2026-09-30T00:00:00Z',
  can_cancel: true,
})

test.use({ acceptDownloads: true })

test('queue status and cancellation stay truthful through disconnection and reopening', async ({ page }, testInfo) => {
  let disconnected = true
  let accepted = false
  let finished = false
  let writes = 0
  let release!: () => void
  const cancellation = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/system/job-queues', route => route.fulfill(disconnected
    ? { status: 503, json: { detail: '隔离验收：读取失败' } }
    : { json: { lanes: [
      { lane: 'language_table', label: '语言表', running: finished ? null : { ...queueJob('a', 'language_table'), cancel_requested: accepted, can_cancel: !accepted }, queued: [] },
      { lane: 'quick_announcement', label: '快速/公告', running: { ...queueJob('b', 'quick_announcement'), archive_committed: true, can_cancel: false }, queued: [] },
    ] } }))
  await page.route('**/api/system/job-queues/a/cancel', async route => {
    writes += 1
    if (writes === 1) return route.fulfill({ status: 503, json: { detail: '取消失败，请重试' } })
    await cancellation
    accepted = true
    disconnected = true
    await route.fulfill({ json: { status: 'running', cancel_requested: true } })
  })
  await page.setViewportSize({ width: 320, height: 568 })
  await page.goto(baseURL)
  const workbenchMenu = page.getByRole('button', { name: '工作台菜单', exact: true })
  await expect(workbenchMenu).toBeVisible()
  await expect(page.getByTestId('operator-identity-trigger')).toBeHidden()
  // Cloud task validation can open the nickname dialog while the menu is collapsed.
  await page.evaluate(() => window.dispatchEvent(new Event('lws:open-operator-identity')))
  await expect(page.getByTestId('operator-identity-dialog')).toBeVisible()
  await expect(page.getByText('线上启动 AI 任务前必须设置。', { exact: false })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('operator-identity-dialog')).toHaveCount(0)
  await workbenchMenu.click()
  await expect(page.getByTestId('operator-identity-trigger')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(workbenchMenu).toHaveAttribute('aria-expanded', 'false')
  await expect(workbenchMenu).toBeFocused()
  await page.getByTestId('active-jobs-badge').click()
  const panel = page.getByTestId('active-jobs-panel')
  const running = page.getByTestId('queue-job-a')
  const cancel = page.getByTestId('queue-cancel-a')
  const refresh = page.getByRole('button', { name: '重新连接', exact: true })
  await expect(panel).toContainText('暂时无法读取任务')
  await expect(panel).not.toContainText('当前通道没有任务')
  disconnected = false
  await refresh.click()
  await expect(running).toContainText('运行中')
  await expect(page.getByTestId('queue-cancel-b')).toBeDisabled()
  disconnected = true
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(running.locator('.active-jobs-item-state')).toHaveText('上次读取：运行中')
  await expect(page.getByTestId('queue-job-b')).toContainText('归档已提交；完成状态待确认')
  await cancel.click()
  const confirmation = page.getByRole('alertdialog', { name: '取消后台任务' })
  const back = page.getByTestId('confirm-modal-cancel')
  const confirm = page.getByTestId('confirm-modal-confirm')
  await expect(confirmation).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: testInfo.outputPath('queue-confirmation-320.png') })
  await expect(back).toBeFocused()
  await page.keyboard.press('Shift+Tab')
  await expect(confirm).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(back).toBeFocused()
  const readable = await confirmation.evaluate(element => Array.from(element.querySelectorAll('h3, p, button')).every(node =>
    parseFloat(getComputedStyle(node).fontSize) >= 16 && (node.tagName !== 'BUTTON' || node.getBoundingClientRect().height >= 44)))
  expect(readable).toBe(true)
  await page.keyboard.press('Escape')
  await expect(confirmation).toHaveCount(0)
  await expect(cancel).toBeFocused()
  await expect(cancel).toBeEnabled()
  expect(writes).toBe(0)
  await cancel.click()
  await confirm.click()
  await expect(running).toContainText('取消失败，请重试')
  await expect(cancel).toHaveText('重试取消')
  await cancel.click()
  await confirm.click()
  try {
    await expect.poll(() => writes).toBe(2)
    await panel.getByRole('button', { name: '关闭', exact: true }).click()
    await page.getByTestId('active-jobs-badge').click()
    await expect(cancel).toBeDisabled()
    await expect(cancel).toHaveText('取消中...')
    release()
    await expect(running.locator('.active-jobs-item-state')).toHaveText('取消已受理，停止待确认')
    await expect(cancel).toHaveText('等待停止')
    await expect(cancel).toBeDisabled()
    expect(writes).toBe(2)
    await page.screenshot({ path: testInfo.outputPath('queue-accepted-offline-320.png') })
    disconnected = false
    await refresh.click()
    await expect(running.locator('.active-jobs-item-state')).toHaveText('正在停止，等待当前步骤结束')
    await page.setViewportSize({ width: 1280, height: 800 })
    await expect(workbenchMenu).toBeHidden()
    await expect(page.getByTestId('operator-identity-trigger')).toBeVisible()
    await page.screenshot({ path: testInfo.outputPath('queue-reconnected-1280.png') })
    finished = true
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await expect(running).toHaveCount(0)
    await expect(page.getByTestId('active-jobs-badge')).toContainText('1')
  } finally {
    release()
  }
})

test('canceling a task that just committed its archive shows an alert on that task', async ({ page }) => {
  let committed = false
  const job = queueJob('archive-finalizing', 'language_table')
  await page.route('**/api/projects', route => route.fulfill({ json: [] }))
  await page.route('**/api/system/job-queues', route => route.fulfill({ json: { lanes: [{
    lane: job.lane, label: '语言表', queued: [],
    running: { ...job, archive_committed: committed, can_cancel: !committed },
  }] } }))
  await page.route('**/api/system/job-queues/archive-finalizing/cancel', route => {
    committed = true
    return route.fulfill({ status: 409, json: { detail: {
      code: 'archive_already_committed',
      message: '译文归档已提交，任务正在完成或已完成，不能再取消；已归档结果会保留。',
    } } })
  })

  await page.goto(baseURL)
  await page.getByTestId('active-jobs-badge').click()
  await page.getByTestId('queue-cancel-archive-finalizing').click()
  await page.getByTestId('confirm-modal-confirm').click()
  await expect(page.getByTestId('queue-job-archive-finalizing').getByRole('alert'))
    .toContainText('译文归档已提交，任务正在完成或已完成，不能再取消')
})

test('glossary workbook auto-selects EN KR JP and commits all three languages', async ({ page, request }) => {
  const workbook = execFileSync(process.env.LWS_E2E_PYTHON || 'python', ['-X', 'utf8', '-c', `
from io import BytesIO
from openpyxl import Workbook
import sys

wb = Workbook()
ws = wb.active
ws.append(["ID", "CN", "EN", "KR", "JP"])
ws.append(["W-1", "战机", "Warplane", "전투기", "戦闘機"])
output = BytesIO()
wb.save(output)
wb.close()
sys.stdout.buffer.write(output.getvalue())
`])
  const projectName = `E2E Glossary Auto Languages ${Date.now()}`
  const project = await request.post(`${baseURL}/api/projects`, {
    data: { name: projectName, type: 'glossary' },
  }).then(response => response.json())

  await page.goto(baseURL)
  await page.getByRole('button', { name: projectName }).click()
  await page.getByRole('button', { name: '术语表', exact: true }).click()
  await page.getByRole('button', { name: '导入术语表', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '导入已确认术语' })
  await dialog.getByLabel('上传新文件').setInputFiles({
    name: 'terms.xlsx',
    mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    buffer: workbook,
  })
  for (const language of ['en', 'ko', 'ja']) {
    await expect(dialog.getByTestId(`archive-import-language-${language}`)).toHaveAttribute('aria-pressed', 'true')
  }
  await dialog.getByTestId('archive-import-analyze').click()
  const committed = page.waitForResponse(response => response.request().method() === 'POST'
    && new URL(response.url()).pathname === `/api/projects/${project.id}/glossary/import/commit`)
  await dialog.getByTestId('archive-import-commit').click()
  const response = await committed
  if (!response.ok()) throw new Error(await response.text())
  const terms = await request.get(`${baseURL}/api/projects/${project.id}/glossary`).then(response => response.json())
  expect(terms).toEqual(expect.arrayContaining([
    expect.objectContaining({ source: '战机', language: 'en', target: 'Warplane' }),
    expect.objectContaining({ source: '战机', language: 'ko', target: '전투기' }),
    expect.objectContaining({ source: '战机', language: 'ja', target: '戦闘機' }),
  ]))
})

test('user can complete the EN localization workflow from project tabs', async ({ page, request }) => {
  await request.patch(`${baseURL}/api/settings`, {
    data: {
      provider: 'test-fake',
      protocol: 'chat-completions',
      api_key: '',
      model: 'test-fake-localization',
      batch_size: 24,
    },
  })

  const projectName = `E2E 小小战机 ${Date.now()}`

  await page.goto(baseURL)
  await expect(page.getByRole('heading', { name: '本地化工作台' })).toBeVisible()

  await page.locator('.new-project-btn').click()
  await expect(page.getByRole('heading', { name: '新建本地化项目' })).toBeVisible()
  await page.getByPlaceholder('例如：星际边境 / 机甲纪元').fill(projectName)
  await page.locator('.modal select').selectOption({ label: '科幻 SLG' })
  await page.getByPlaceholder('目标用户、题材、语气要求').fill('来源：E2E 合成语言表。目标语言：英语 EN。风格：短句准确。')
  await page.getByRole('button', { name: '创建' }).click()

  await expect(page.getByRole('heading', { name: projectName })).toBeVisible({ timeout: 15000 })
  await expect(page.locator('.stat-grid')).toContainText('语言包任务')
  await expect(page.locator('.stat-grid')).toContainText('公告任务')
  await expect(page.locator('.stat-grid')).toContainText('已归档文本')
  await expect(page.getByRole('button', { name: projectName })).toBeVisible()

  await page.locator('summary', { hasText: '资料与重新分析' }).click()
  const materialCard = page.locator('.material-card')
  await materialCard.getByLabel('题材/分类').fill('飞行射击')
  await materialCard.getByLabel('投进去的信息 / 本次分析补充').fill('来源：synthetic-language.xlsx\n目标语言：英语 EN\n风格：UI 短句清晰，术语统一。')
  await materialCard.getByRole('button', { name: '保存资料说明' }).click()
  await expect(page.getByText('项目元信息已保存')).toBeVisible()

  await materialCard.getByLabel('投进去的信息 / 本次分析补充').fill('小小战机：飞行射击项目，资源、战机、任务、奖励术语需统一。')
  await materialCard.getByRole('button', { name: '重新分析项目' }).click()
  await expect(page.getByText(/项目(提示词已生成|分析完成)/)).toBeVisible({ timeout: 20000 })
  const promptView = page.locator('.reference-card pre').first()
  await expect(promptView).toContainText('\u5fc5\u987b\u4fdd\u7559')
  await expect(promptView).not.toContainText('JSONL')
  await page.locator('.reference-card .card-actions button').nth(1).click()
  const manualPrompt = '\u4eba\u5de5\u4fee\u8ba2\u9879\u76ee\u63d0\u793a\u8bcd\uff1a\u4fdd\u6301 UI \u7b80\u6d01\uff0c\u672f\u8bed\u4e25\u683c\u6309\u9879\u76ee\u8868\u6267\u884c\u3002'
  await page.locator('textarea.prompt-editor').fill(manualPrompt)
  const promptProject = await request.get(`${baseURL}/api/projects`)
    .then((response) => response.json())
    .then((items) => items.find((item: { name: string }) => item.name === projectName))
  expect(promptProject).toBeTruthy()
  const promptSave = page.waitForResponse((response) => (
    response.request().method() === 'PATCH'
    && new URL(response.url()).pathname === `/api/projects/${promptProject.id}`
    && response.request().postDataJSON().prompt_text === manualPrompt
  ))
  const [, promptSaveResponse] = await Promise.all([
    page.locator('.reference-card .row-actions .btn-primary').click(),
    promptSave,
  ])
  expect(promptSaveResponse.ok()).toBeTruthy()
  await expect(page.locator('textarea.prompt-editor')).toHaveCount(0)
  const promptSavedProject = await request.get(`${baseURL}/api/projects/${promptProject.id}`)
    .then((response) => response.json())
  expect(promptSavedProject.prompt_text).toBe(manualPrompt)
  expect(promptSavedProject.profile.prompts_by_language.en).toBe(manualPrompt)
  expect(promptSavedProject.profile.display_prompts_by_language.en).toBe(manualPrompt)

  await page.getByRole('button', { name: '术语表', exact: true }).click()
  await page.getByTestId('manual-glossary-tools').locator('summary').click()
  await page.locator('input[name="term_key"]').fill('T-1')
  await page.locator('input[name="source"]').fill('战机')
  await page.locator('input[name="target"]').fill('Warplane')
  await page.locator('input[name="category"]').fill('unit')
  await page.locator('input[name="note"]').fill('E2E manual glossary assertion')
  await page.getByRole('button', { name: '+ 新增 EN' }).click()
  await expect(inlineStatus(page, '词条已新增')).toBeVisible()
  await page.getByTestId('glossary-search').fill('战机')
  const glossaryRow = page.locator('.glossary-table tbody tr').first()
  await expect(glossaryRow.getByText('战机')).toBeVisible()
  await expect(glossaryRow.getByText('Warplane')).toBeVisible()
  await glossaryRow.getByRole('button', { name: '编辑' }).click()
  await glossaryRow.locator('input').nth(2).fill('Fighter Jet')
  await glossaryRow.getByRole('button', { name: '保存' }).click()
  await expect(inlineStatus(page, '词条已保存')).toBeVisible()
  await expect(glossaryRow.getByText('Fighter Jet')).toBeVisible()

  const projects = await request.get(`${baseURL}/api/projects`)
  const project = (await projects.json()).find((item: { name: string }) => item.name === projectName)
  expect(project).toBeTruthy()
  const exportedGlossary = await request.get(`${baseURL}/api/projects/${project.id}/glossary/export?format=json`)
  const exportedTerms = (await exportedGlossary.json()).terms
  expect(exportedTerms).toContainEqual(expect.objectContaining({ source: '战机', target: 'Fighter Jet', target_alt: '' }))
  expect(Object.keys(exportedTerms[0])).not.toContain('source_type')
  expect(Object.keys(exportedTerms[0])).not.toContain('confirmed')

  await page.getByRole('button', { name: '翻译', exact: true }).click()
  await page.locator('label.upload-box', { hasText: '上传待翻译表格' }).locator('input[type="file"]').setInputFiles(sourceWorkbook)
  await expect(page.locator('.selected-input span', { hasText: fileStem(sourceWorkbook) })).toBeVisible({ timeout: 15000 })
  await expect(page.getByTestId('formal-translate')).toBeEnabled()
  const translationCreated = page.waitForResponse((response) => response.request().method() === 'POST'
    && new URL(response.url()).pathname === '/api/runs' && response.request().postDataJSON().kind === 'translation')
  await page.getByTestId('formal-translate').click()
  const translationResponse = await translationCreated
  expect(translationResponse.ok()).toBeTruthy()
  const translationRequest = translationResponse.request().postDataJSON()
  expect(translationRequest.translation_task_id).toMatch(/^translation-task-/)
  const translationRun = await translationResponse.json()
  expect(translationRun.metadata.translation_task_id).toBe(translationRequest.translation_task_id)
  await expect(inlineStatus(page, 'EN 翻译和 QA 已通过，最终产物已归档。')).toBeVisible({ timeout: 120000 })
  await expect(page.getByText('最近翻译任务')).toBeVisible()
  await expect(page.getByText('已通过').first()).toBeVisible()

  await page.getByRole('button', { name: '校对', exact: true }).click()
  await expect(page.locator('.qa-outcome-panel')).toContainText('QA 已通过')
  await expect(page.locator('.qa-outcome-panel')).toContainText('已译语言表（EN）')
  await expect(page.locator('.qa-outcome-panel')).not.toContainText('QA final workbook')
  await expect(page.locator('.qa-outcome-panel')).not.toContainText('result_en')
  await expect(page.locator('.qa-outcome-panel')).toContainText('上一翻译结果')
  await page.locator('details.qa-input-details > summary').click()
  const continuationCreated = page.waitForResponse((response) => response.request().method() === 'POST'
    && new URL(response.url()).pathname === '/api/runs' && response.request().postDataJSON().kind === 'qa')
  await page.getByTestId('run-qa').click()
  const continuationResponse = await continuationCreated
  expect(continuationResponse.ok()).toBeTruthy()
  expect(continuationResponse.request().postDataJSON()).toMatchObject({
    source_run_id: translationRun.id, translation_task_id: translationRequest.translation_task_id,
  })
  const continuationRun = await continuationResponse.json()
  await expect.poll(async () => (await request.get(`${baseURL}/api/runs/${continuationRun.id}`).then((response) => response.json())).status).toBe('passed')
  const completedContinuation = await request.get(`${baseURL}/api/runs/${continuationRun.id}`).then((response) => response.json())
  expect(completedContinuation.metadata.translation_task_id).toBe(translationRequest.translation_task_id)
  await expect(page.locator('.qa-outcome-panel.ready')).toContainText('QA 已通过')

  await page.getByRole('button', { name: '交付', exact: true }).click()
  await expect(page.locator('.card-title .left', { hasText: '最终交付' })).toBeVisible()
  await expect(page.locator('.delivery-card').first()).toBeVisible({ timeout: 30000 })
  await expect(page.getByText('本次 QA', { exact: true })).toBeVisible()
  await expect(page.getByText('当前交付', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '生成交付文件' }).click()
  await expect(inlineStatus(page, '最终交付已生成：2 个文件')).toBeVisible({ timeout: 30000 })
  await expect(page.getByRole('link', { name: '下载最终译文' })).toBeVisible()
  await expect(page.getByRole('link', { name: '下载修改记录' })).toBeVisible()
  const deliveredRun = await request.get(`${baseURL}/api/runs/${continuationRun.id}`).then((response) => response.json())
  expect(deliveredRun.metadata.translation_task_state).toBe('delivered')
  await page.getByRole('button', { name: '翻译', exact: true }).click()
  const nextTranslationCreated = page.waitForResponse((response) => response.request().method() === 'POST'
    && new URL(response.url()).pathname === '/api/runs' && response.request().postDataJSON().kind === 'translation')
  await page.getByTestId('formal-translate').click()
  const nextTranslationResponse = await nextTranslationCreated
  expect(nextTranslationResponse.ok()).toBeTruthy()
  const nextTranslationRequest = nextTranslationResponse.request().postDataJSON()
  expect(nextTranslationRequest.input_artifact_id).toBe(translationRequest.input_artifact_id)
  expect(nextTranslationRequest.translation_task_id).toMatch(/^translation-task-/)
  expect(nextTranslationRequest.translation_task_id).not.toBe(translationRequest.translation_task_id)
  const nextTranslationRun = await nextTranslationResponse.json()
  expect(nextTranslationRun.metadata.translation_task_id).toBe(nextTranslationRequest.translation_task_id)
  await expect.poll(async () => (await request.get(`${baseURL}/api/runs/${nextTranslationRun.id}`).then((response) => response.json())).status, { timeout: 120000 }).toBe('passed')
  await expect(page.getByTestId('formal-translate')).toBeEnabled()
  await page.getByRole('button', { name: '交付', exact: true }).click()
  await page.getByTestId(`delivery-generate-${nextTranslationRun.id}`).click()
  await expect(page.getByTestId(`delivery-current-${nextTranslationRun.id}`).getByRole('button', { name: '重新生成交付', exact: true })).toBeVisible()
  await page.locator('main').getByRole('button', { name: '新翻译任务', exact: true }).click()
  await expect(page.getByTestId('step-menu-toggle')).toContainText('项目资料')
  await expect(page.locator('.workflow-file-link')).toHaveCount(0)
})

test('multilingual task stays in one flow through translation, QA overview, and merged delivery', async ({ page, request }) => {
  await request.patch(`${baseURL}/api/settings`, {
    data: {
      provider: 'test-fake',
      protocol: 'chat-completions',
      api_key: '',
      model: 'test-fake-localization',
      batch_size: 24,
    },
  })
  const projectName = `E2E Multilingual Closed Loop ${Date.now()}`
  const project = await request.post(`${baseURL}/api/projects`, {
    data: { name: projectName, type: 'QA', description: 'Multilingual closed-loop regression.' },
  }).then((response) => response.json())
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'lws-multilingual-loop-'))
  const workbook = path.join(root, 'multilingual-loop.xlsx')
  execFileSync(process.env.LWS_E2E_PYTHON || 'python', ['-X', 'utf8', '-c', `
from openpyxl import Workbook
import sys
wb = Workbook()
ws = wb.active
ws.title = "Sheet1"
ws.append(["ID", "CN", "EN", "FR", "IT"])
ws.append([1, "领取奖励", "", "", ""])
ws.append([2, "开始游戏", "", "", ""])
wb.save(sys.argv[1])
wb.close()
`, workbook])
  const sourceArtifact = await request.post(`${baseURL}/api/projects/${project.id}/files?kind=language_table`, {
    multipart: {
      file: {
        name: fileName(workbook),
        mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        buffer: fs.readFileSync(workbook),
      },
    },
  }).then((response) => response.json())

  await page.goto(baseURL)
  await page.getByRole('button', { name: projectName }).click()
  await page.locator('.sidebar').getByRole('button', { name: /新翻译任务/ }).click()
  await selectWizardStep(page, 4)
  await page.locator('.step-panel.active label.asset-select select').selectOption(sourceArtifact.id)
  await selectWizardStep(page, 7)
  await expect(page.locator('[data-testid^="multilingual-language-"]')).toHaveCount(3)
  await page.getByTestId('multilingual-translate').click()

  await expect(page.locator('[data-testid^="multilingual-language-"][data-state="ready"]')).toHaveCount(3, { timeout: 120000 })
  await expect(page.getByRole('heading', { name: 'AI 翻译', exact: true })).toBeVisible()
  await page.locator('.translation-actions').getByRole('button', { name: '进入 QA', exact: true }).click()

  await expect(page.getByTestId('multilingual-qa-actions')).toContainText('当前可合并 3 种')
  await page.getByTestId('multilingual-go-delivery').click()
  await expect(page.getByTestId('multilingual-delivery-results').locator(':scope > div')).toHaveCount(3, { timeout: 30000 })
  await expect(page.locator('.workflow-file-link')).toHaveCount(2)
  await expect(page.getByTestId('wizard-generate-delivery')).toHaveCount(0)
  await expect(page.getByRole('button', { name: '返回项目', exact: true })).toBeVisible()
  await expect(page.getByTestId('start-next-translation-task')).toHaveText(/开始下一翻译任务/)
  await page.getByRole('button', { name: '返回项目', exact: true }).click()
  await page.locator('main').getByRole('button', { name: '新翻译任务', exact: true }).click()
  await expect(page.getByTestId('step-menu-toggle')).toContainText('项目资料')
  await selectWizardStep(page, 4)
  await expect(page.locator('.step-panel.active label.asset-select select')).toHaveValue('')
})

test('quick task translates pasted text and shows copyable result in step three', async ({ page, request }) => {
  await request.patch(`${baseURL}/api/settings`, {
    data: { provider: 'test-fake', protocol: 'chat-completions', api_key: '', model: 'test-fake-localization', batch_size: 1 },
  })
  const projectName = `E2E Quick Paste ${Date.now()}`
  const project = await request.post(`${baseURL}/api/projects`, {
    data: { name: projectName, type: 'quick-task', description: 'Quick pasted text smoke.' },
  }).then((response) => response.json())
  await request.post(`${baseURL}/api/projects/${project.id}/glossary`, {
    data: { source: '开始游戏', target: 'Start Game', language: 'en', source_type: 'manual', confirmed: true },
  })

  await page.goto(baseURL)
  await page.getByRole('button', { name: projectName }).click()
  await page.getByTestId('quick-task-entry').click()
  const taskId = await page.getByTestId('quick-task-id').getAttribute('data-task-id')
  const deletedRequests: string[] = []
  page.on('request', (outgoing) => { if (outgoing.method() === 'DELETE') deletedRequests.push(outgoing.url()) })
  await expect(page.getByTestId('quick-text-input')).toBeVisible()
  await page.getByTestId('quick-text-input').fill('开始游戏\n保存 {0}\n')
  await page.getByTestId('quick-text-next').click()
  await expect(page.getByTestId('quick-reference-next')).toBeVisible({ timeout: 15000 })
  const references: Array<{ id: string; name: string; content: string }> = []
  for (const [name, content] of [['remove-reference.txt', 'Use formal language.'], ['keep-reference.txt', 'Keep UI labels concise.']]) {
    const uploaded = page.waitForResponse((response) => response.request().method() === 'POST'
      && new URL(response.url()).pathname === `/api/projects/${project.id}/files`
      && new URL(response.url()).searchParams.get('kind') === 'quick_reference')
    await page.getByTestId('quick-reference-upload').locator('input[type="file"]').setInputFiles({ name, mimeType: 'text/plain', buffer: Buffer.from(content) })
    const response = await uploaded
    expect(response.ok()).toBeTruthy()
    references.push({ id: (await response.json()).id, name, content })
    await expect(page.getByTestId('quick-reference-item')).toHaveCount(references.length)
  }
  await page.getByRole('button', { name: `移除参考 ${references[0].name}`, exact: true }).click()
  await expect(page.getByTestId('quick-reference-item')).toHaveCount(1)
  await expect(page.getByTestId('quick-reference-item').getByRole('button', { name: `移除参考 ${references[1].name}`, exact: true })).toBeVisible()
  const removedReference = await request.get(`${baseURL}/api/projects/${project.id}/artifacts/${references[0].id}/download`)
  expect(removedReference.ok()).toBeTruthy()
  expect(await removedReference.text()).toBe(references[0].content)
  expect(deletedRequests).toEqual([])
  await page.getByTestId('quick-reference-next').click()
  await expect(page.getByTestId('quick-objective-qa')).toBeDisabled()
  await expect(page.getByTestId('quick-qa-restriction')).toContainText('校对请上传包含原文和已有译文的语言表')
  await expect(page.getByTestId('quick-objective-translate')).toBeEnabled()
  await page.getByTestId('quick-objective-translate').click()
  const created = page.waitForResponse((response) => response.request().method() === 'POST'
    && new URL(response.url()).pathname === '/api/runs')
  await page.getByTestId('quick-task-start').click()
  const createdResponse = await created
  expect(createdResponse.ok()).toBeTruthy()
  expect(createdResponse.request().postDataJSON()).toMatchObject({ kind: 'translation', reference_artifact_ids: [references[1].id] })

  await expect(page.getByTestId('quick-text-result')).toContainText('TestFake', { timeout: 60000 })
  await expect(page.getByTestId('quick-text-result')).toContainText('{0}')
  await expect(page.getByTestId('quick-result-copy')).toBeVisible()
  await expect(page.getByTestId('quick-result-download')).toBeVisible()
  await expect(page.locator('.header-actions .status')).toContainText('交付已完成')
  await expect(page.getByTestId('quick-task-start')).toHaveCount(0)
  await expect(page.getByTestId('quick-objective-qa')).toHaveCount(0)
  const completedInfo = page.getByTestId('quick-completed-info')
  await expect(completedInfo).toBeVisible()
  await expect(completedInfo).not.toHaveAttribute('open', '')
  await completedInfo.locator('summary').click()
  await expect(completedInfo).toContainText(references[1].name)
  await expect(completedInfo).not.toContainText(references[0].name)
  await page.getByTestId('quick-start-next-task').click()
  await expect(page.getByTestId('quick-task-id')).not.toHaveAttribute('data-task-id', taskId!)
  await expect(page.locator('.quick-steps .quick-step.active')).toContainText('投入内容')
  await expect(page.getByTestId('quick-text-input')).toHaveValue('')
  await expect(page.getByTestId('quick-delivery-result')).toHaveCount(0)
  await expect(page.getByTestId('quick-completed-info')).toHaveCount(0)
  await page.getByTestId('quick-text-input').fill('开始游戏')
  await page.getByTestId('quick-text-next').click()
  await expect(page.locator('.quick-reference-summary')).toContainText('已上传 0 个参考')
  await expect(page.getByTestId('quick-reference-item')).toHaveCount(0)
  expect(deletedRequests).toEqual([])
})

for (const variant of [
  { kind: 'glossary', tab: '术语表', tools: 'manual-glossary-tools', keyField: 'term_key', saved: '词条已新增' },
  { kind: 'translations', tab: '译文归档', tools: 'manual-archive-tools', keyField: 'entry_key', saved: '译文条目已保存' },
] as const) {
  test(`manual asset additions keep drafts and prevent duplicate writes: ${variant.kind}`, async ({ page, request }) => {
    const projectResponse = await request.post(`${baseURL}/api/projects`, {
      data: { name: `E2E Manual ${variant.kind} ${Date.now()}`, type: 'QA', description: 'Manual add failure recovery.' },
    })
    expect(projectResponse.ok()).toBeTruthy()
    const project = await projectResponse.json()
    const projectPath = `/api/projects/${project.id}`
    const assetPath = `${projectPath}/${variant.kind}`
    let phase: 'reject' | 'slow' | 'refresh-fails' = 'reject'
    let writes = 0
    let failSnapshot = false
    let release!: () => void
    const pendingWrite = new Promise<void>(resolve => { release = resolve })
    await page.route(url => url.pathname === projectPath && url.searchParams.get('include_archives') === 'false', route => (
      failSnapshot
        ? route.fulfill({ status: 503, json: { detail: '隔离验收：快照刷新暂不可用' } })
        : route.continue()
    ))
    await page.route(url => url.pathname === assetPath, async route => {
      if (route.request().method() !== 'POST') return route.continue()
      writes += 1
      if (phase === 'reject') return route.fulfill({ status: 503, json: { detail: '隔离验收：新增暂不可用' } })
      if (phase === 'slow') {
        await pendingWrite
        return route.continue()
      }
      const response = await route.fetch()
      expect(response.ok()).toBeTruthy()
      failSnapshot = true
      await route.fulfill({ response })
    })

    await page.goto(baseURL)
    await page.getByRole('button', { name: project.name }).click()
    await page.getByRole('button', { name: variant.tab, exact: true }).click()
    const tools = page.getByTestId(variant.tools)
    await tools.locator('summary').click()
    const form = tools.locator('form')
    const submit = form.locator('button.btn-primary')
    const language = tools.getByRole('button', { name: 'FR 法语', exact: true })
    await tools.getByRole('button', { name: 'EN 英语', exact: true }).click()
    const fields: Record<string, string> = {
      [variant.keyField]: 'manual.item.1', source: '手动新增保留草稿', target: 'Keep the manual draft', note: 'Manual failure regression',
    }
    if (variant.kind === 'glossary') fields.category = 'manual-check'
    for (const [name, value] of Object.entries(fields)) await form.locator(`input[name="${name}"]`).fill(value)

    await submit.click()
    await expect(tools.getByRole('alert')).toContainText('隔离验收：新增暂不可用')
    await expect(tools.getByRole('alert')).toContainText('输入已保留')
    for (const [name, value] of Object.entries(fields)) await expect(form.locator(`input[name="${name}"]`)).toHaveValue(value)
    await expect(submit).toBeEnabled()
    expect(writes).toBe(1)
    expect(await request.get(`${baseURL}${assetPath}`).then(response => response.json())).toEqual([])

    phase = 'slow'
    try {
      await submit.click()
      await expect.poll(() => writes).toBe(2)
      await expect(form).toHaveAttribute('aria-busy', 'true')
      await expect(submit).toBeDisabled()
      await expect(language).toBeDisabled()
      for (const name of Object.keys(fields)) await expect(form.locator(`input[name="${name}"]`)).toBeDisabled()
      // Duplicate submit events must also respect the synchronous in-flight lock.
      await form.evaluate(element => {
        const currentForm = element as HTMLFormElement
        currentForm.requestSubmit()
        currentForm.requestSubmit()
      })
      release()
      await expect(form).toHaveAttribute('aria-busy', 'false')
      await expect(submit).toBeEnabled()
      await expect(language).toBeEnabled()
      await expect(tools.getByRole('alert')).toHaveCount(0)
      for (const name of Object.keys(fields)) await expect(form.locator(`input[name="${name}"]`)).toHaveValue('')
      await expect(inlineStatus(page, variant.saved)).toBeVisible()
      const persisted = await request.get(`${baseURL}${assetPath}`).then(response => response.json())
      expect(persisted).toHaveLength(1)
      expect(persisted[0]).toMatchObject({ ...fields, language: 'en' })
      expect(writes).toBe(2)
    } finally {
      release()
    }

    phase = 'refresh-fails'
    const secondFields = { ...fields, [variant.keyField]: 'manual.item.2', source: '刷新失败但已保存', target: 'Saved before refresh failure' }
    for (const [name, value] of Object.entries(secondFields)) await form.locator(`input[name="${name}"]`).fill(value)
    const refreshFailed = page.waitForResponse(response => response.request().method() === 'GET'
      && new URL(response.url()).pathname === projectPath && response.status() === 503)
    await submit.click()
    await refreshFailed
    await expect(page.locator('.header-actions .status')).toContainText(`${variant.saved}，但列表刷新失败`)
    await expect(page.locator('.header-actions .status')).toContainText('不要重复新增')
    await expect(submit).toBeEnabled()
    await expect(tools.getByRole('alert')).toHaveCount(0)
    for (const name of Object.keys(secondFields)) await expect(form.locator(`input[name="${name}"]`)).toHaveValue('')
    const persisted = await request.get(`${baseURL}${assetPath}`).then(response => response.json())
    expect(persisted).toHaveLength(2)
    expect(persisted).toContainEqual(expect.objectContaining({ ...secondFields, language: 'en' }))
    expect(writes).toBe(3)
  })
}

test('confirmed glossary edits preserve an empty note', async ({ page, request }) => {
  const project = await request.post(`${baseURL}/api/projects`, {
    data: { name: `E2E Glossary Empty Note ${Date.now()}`, type: 'glossary', description: 'Target-only edits preserve an empty note.' },
  }).then((response) => response.json())
  const term = await request.post(`${baseURL}/api/projects/${project.id}/glossary`, {
    data: { term_key: 'term.start', source: '开始游戏', target: 'Start Game', language: 'en', source_type: 'manual', confirmed: true, note: '' },
  }).then((response) => response.json())
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto(baseURL)
  await page.getByRole('button', { name: project.name }).click()
  await page.getByRole('button', { name: '术语表', exact: true }).click()
  const row = page.locator('table.glossary-table > tbody > tr').first()
  const isRowSave = (response: Response) => response.request().method() === 'PATCH'
    && new URL(response.url()).pathname === `/api/projects/${project.id}/glossary/by-source-key`

  const noteCell = row.locator(':scope > td').nth(4)
  await expect(noteCell).toHaveText('-')
  await row.getByRole('button', { name: '编辑', exact: true }).click()
  await expect(row.locator('input').nth(4)).toHaveValue('')
  await row.locator('input').nth(2).fill('Start Game Revised')
  const targetOnlySaved = page.waitForResponse(isRowSave)
  await row.getByRole('button', { name: '保存', exact: true }).click()
  const targetOnlyResponse = await targetOnlySaved
  expect(targetOnlyResponse.ok()).toBeTruthy()
  expect(targetOnlyResponse.request().postDataJSON()).toMatchObject({ shared: { note: '' }, targets: { en: 'Start Game Revised' } })
  await expect(row.getByText('Start Game Revised', { exact: true })).toBeVisible()
  await expect(noteCell).toHaveText('-')
  const targetOnlyReadback = await request.get(`${baseURL}/api/projects/${project.id}/glossary`).then(response => response.json())
  expect(targetOnlyReadback.find((item: { id: string }) => item.id === term.id)).toMatchObject({ target: 'Start Game Revised', note: '' })
})

test('glossary revision conflict preserves the draft until explicit resave or adoption', async ({ page, request }) => {
  const project = await request.post(`${baseURL}/api/projects`, {
    data: { name: `E2E Glossary Conflict ${Date.now()}`, type: 'glossary', description: 'Concurrent edit recovery.' },
  }).then((response) => response.json())
  const term = await request.post(`${baseURL}/api/projects/${project.id}/glossary`, {
    data: { term_key: 'term.start', source: '开始游戏', target: 'Start Game', language: 'en', source_type: 'manual', confirmed: true, note: '' },
  }).then((response) => response.json())
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto(baseURL)
  await page.getByRole('button', { name: project.name }).click()
  await page.getByRole('button', { name: '术语表', exact: true }).click()
  const row = page.locator('table.glossary-table > tbody > tr').first()
  const conflict = page.getByTestId('glossary-edit-conflict')
  const isRowSave = (response: Response) => response.request().method() === 'PATCH'
    && new URL(response.url()).pathname === `/api/projects/${project.id}/glossary/by-source-key`

  await row.getByRole('button', { name: '编辑', exact: true }).click()
  await row.locator('input').nth(2).fill('My Draft')
  const remoteUpdate = await request.patch(`${baseURL}/api/projects/${project.id}/glossary/${term.id}`, { data: { target: 'Server Latest' } })
  expect(remoteUpdate.ok()).toBeTruthy()
  const rejected = page.waitForResponse(isRowSave)
  await row.getByRole('button', { name: '保存', exact: true }).click()
  expect((await rejected).status()).toBe(409)
  await expect(conflict).toContainText('你的草稿已保留')
  await expect(row.locator('input').nth(2)).toHaveValue('My Draft')
  const comparison = conflict.getByRole('table', { name: '术语冲突对照' })
  await expect(comparison).toContainText('Server Latest')
  await expect(comparison).toContainText('My Draft')
  let persisted = await request.get(`${baseURL}/api/projects/${project.id}/glossary`).then((response) => response.json())
  expect(persisted.find((item: { id: string }) => item.id === term.id).target).toBe('Server Latest')
  const saved = page.waitForResponse(isRowSave)
  await conflict.getByRole('button', { name: '用我的草稿重新保存', exact: true }).click()
  expect((await saved).ok()).toBeTruthy()
  await expect(inlineStatus(page, '词条已保存')).toBeVisible()
  await expect(conflict).toHaveCount(0)
  await expect(row.getByText('My Draft', { exact: true })).toBeVisible()
  persisted = await request.get(`${baseURL}/api/projects/${project.id}/glossary`).then((response) => response.json())
  expect(persisted.find((item: { id: string }) => item.id === term.id).target).toBe('My Draft')

  await row.getByRole('button', { name: '编辑', exact: true }).click()
  await row.locator('input').nth(2).fill('Discard This Draft')
  const latestUpdate = await request.patch(`${baseURL}/api/projects/${project.id}/glossary/${term.id}`, { data: { target: 'Adopt Server Latest' } })
  expect(latestUpdate.ok()).toBeTruthy()
  const secondConflict = page.waitForResponse(isRowSave)
  await row.getByRole('button', { name: '保存', exact: true }).click()
  expect((await secondConflict).status()).toBe(409)
  await expect(conflict.getByRole('table', { name: '术语冲突对照' })).toContainText('Adopt Server Latest')
  await conflict.getByRole('button', { name: '采用最新内容', exact: true }).click()
  await expect(conflict).toHaveCount(0)
  await expect(row.locator('input').nth(2)).toHaveValue('Adopt Server Latest')
  persisted = await request.get(`${baseURL}/api/projects/${project.id}/glossary`).then((response) => response.json())
  expect(persisted.find((item: { id: string }) => item.id === term.id).target).toBe('Adopt Server Latest')
})

test('translation archive editing restores canceled drafts and resolves revision conflicts', async ({ page, request }) => {
  const project = await request.post(`${baseURL}/api/projects`, {
    data: { name: `E2E Archive Editing ${Date.now()}`, type: 'QA', description: 'Archive cancel and concurrent edit recovery.' },
  }).then(response => response.json())
  const original = { entry_key: 'reward.1', source: '领取奖励', target: 'Claim Reward', note: 'Original note' }
  const entryResponse = await request.post(`${baseURL}/api/projects/${project.id}/translations`, {
    data: { ...original, language: 'en', source_type: 'manual' },
  })
  expect(entryResponse.ok()).toBeTruthy()
  const entry = await entryResponse.json()
  const archivePath = `/api/projects/${project.id}/translations`
  const browserPatches: string[] = []
  page.on('request', outgoing => {
    if (outgoing.method() === 'PATCH' && new URL(outgoing.url()).pathname.startsWith(archivePath)) browserPatches.push(outgoing.url())
  })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto(baseURL)
  await page.getByRole('button', { name: project.name }).click()
  await page.getByRole('button', { name: '译文归档', exact: true }).click()
  const row = page.locator('table.translation-archive-table > tbody > tr').first()
  const conflict = page.getByTestId('translation-edit-conflict')
  const isRowSave = (response: Response) => response.request().method() === 'PATCH'
    && new URL(response.url()).pathname === `${archivePath}/by-source-key`

  await row.getByRole('button', { name: '编辑', exact: true }).click()
  for (const [index, value] of ['discarded.key', '不要保存的原文', 'Discarded target', 'Discarded note'].entries()) {
    await row.locator('input').nth(index).fill(value)
  }
  await row.getByRole('button', { name: '取消', exact: true }).click()
  // Read immediately: cancel must restore the row without a refresh or another edit.
  expect(await row.locator(':scope > td').nth(0).innerText()).toBe(original.entry_key)
  expect(await row.locator(':scope > td').nth(1).innerText()).toBe(original.source)
  expect(await row.locator(':scope > td').nth(2).innerText()).toBe(original.target)
  expect(await row.locator(':scope > td').nth(4).innerText()).toBe(original.note)
  await expect(row.locator('input')).toHaveCount(0)
  await row.getByRole('button', { name: '编辑', exact: true }).click()
  for (const [index, value] of Object.values(original).entries()) await expect(row.locator('input').nth(index)).toHaveValue(value)
  expect(browserPatches).toEqual([])
  const canceledReadback = await request.get(`${baseURL}${archivePath}`).then(response => response.json())
  expect(canceledReadback.find((item: { id: string }) => item.id === entry.id)).toMatchObject(original)

  await row.locator('input').nth(2).fill('My Archive Draft')
  const remoteUpdate = await request.patch(`${baseURL}${archivePath}/${entry.id}`, { data: { target: 'Server Archive Latest' } })
  expect(remoteUpdate.ok()).toBeTruthy()
  const rejected = page.waitForResponse(isRowSave)
  await row.getByRole('button', { name: '保存', exact: true }).click()
  expect((await rejected).status()).toBe(409)
  await expect(conflict).toContainText('你的草稿已保留')
  await expect(row.locator('input').nth(2)).toHaveValue('My Archive Draft')
  const comparison = conflict.getByRole('table', { name: '译文归档冲突对照' })
  await expect(comparison).toContainText('Server Archive Latest')
  await expect(comparison).toContainText('My Archive Draft')
  let persisted = await request.get(`${baseURL}${archivePath}`).then(response => response.json())
  expect(persisted.find((item: { id: string }) => item.id === entry.id).target).toBe('Server Archive Latest')
  const saved = page.waitForResponse(isRowSave)
  await conflict.getByRole('button', { name: '用我的草稿重新保存', exact: true }).click()
  expect((await saved).ok()).toBeTruthy()
  await expect(conflict).toHaveCount(0)
  await expect(row.getByText('My Archive Draft', { exact: true })).toBeVisible()
  persisted = await request.get(`${baseURL}${archivePath}`).then(response => response.json())
  expect(persisted.find((item: { id: string }) => item.id === entry.id)).toMatchObject({ ...original, target: 'My Archive Draft' })

  await row.getByRole('button', { name: '编辑', exact: true }).click()
  await row.locator('input').nth(2).fill('Discard This Archive Draft')
  const latestUpdate = await request.patch(`${baseURL}${archivePath}/${entry.id}`, { data: { target: 'Adopt Archive Latest' } })
  expect(latestUpdate.ok()).toBeTruthy()
  const secondConflict = page.waitForResponse(isRowSave)
  await row.getByRole('button', { name: '保存', exact: true }).click()
  expect((await secondConflict).status()).toBe(409)
  await expect(row.locator('input').nth(2)).toHaveValue('Discard This Archive Draft')
  await expect(comparison).toContainText('Adopt Archive Latest')
  await expect(comparison).toContainText('Discard This Archive Draft')
  expect(browserPatches).toHaveLength(3)
  await conflict.getByRole('button', { name: '采用最新内容', exact: true }).click()
  await expect(conflict).toHaveCount(0)
  await expect(row.locator('input').nth(2)).toHaveValue('Adopt Archive Latest')
  persisted = await request.get(`${baseURL}${archivePath}`).then(response => response.json())
  expect(persisted.find((item: { id: string }) => item.id === entry.id)).toMatchObject({ ...original, target: 'Adopt Archive Latest' })
  expect(browserPatches).toHaveLength(3)
  await row.getByRole('button', { name: '取消', exact: true }).click()
  expect(await row.locator(':scope > td').nth(2).innerText()).toBe('Adopt Archive Latest')
  await expect(row.locator('input')).toHaveCount(0)
  expect(browserPatches).toHaveLength(3)
})

test('translation archive expanding languages preserves existing translations while editing', async ({ page, request }) => {
  const project = await request.post(`${baseURL}/api/projects`, {
    data: { name: `E2E Archive Languages ${Date.now()}`, type: 'QA', description: 'Preserve saved translations when expanding language columns during editing.' },
  }).then(response => response.json())
  const archivePath = `/api/projects/${project.id}/translations`
  const shared = { entry_key: 'reward.multilang', source: '领取奖励', note: 'Shared note', source_type: 'manual' }
  const originalTargets = { en: 'Claim Reward', fr: 'Récupérer la récompense' }
  for (const [language, target] of Object.entries(originalTargets)) {
    const created = await request.post(`${baseURL}${archivePath}`, { data: { ...shared, language, target } })
    expect(created.ok()).toBeTruthy()
  }
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto(baseURL)
  await page.getByRole('button', { name: project.name }).click()
  await page.getByRole('button', { name: '译文归档', exact: true }).click()
  const row = page.locator('table.translation-archive-table > tbody > tr').first()
  const frenchToggle = page.getByTestId('archive-display-lang-fr')
  await expect(frenchToggle).toHaveAttribute('aria-pressed', 'false')
  await expect(row.locator(':scope > td')).toHaveCount(6)
  await expect(row.locator(':scope > td').nth(2)).toHaveText(originalTargets.en)
  await row.getByRole('button', { name: '编辑', exact: true }).click()
  await row.locator('input').nth(2).fill('Claim Updated Reward')
  await frenchToggle.click()
  await expect(frenchToggle).toHaveAttribute('aria-pressed', 'true')
  await expect(row.locator('input').nth(2)).toHaveValue('Claim Updated Reward')
  await expect(row.locator('input').nth(3)).toHaveValue(originalTargets.fr)
  const saving = page.waitForResponse(response => response.request().method() === 'PATCH'
    && new URL(response.url()).pathname === `${archivePath}/by-source-key`)
  await row.getByRole('button', { name: '保存', exact: true }).click()
  const saved = await saving
  expect(saved.ok()).toBeTruthy()
  expect(saved.request().postDataJSON()).toMatchObject({ targets: { en: 'Claim Updated Reward', fr: originalTargets.fr } })
  await expect(row.locator('input')).toHaveCount(0)
  await expect(row.locator(':scope > td').nth(2)).toHaveText('Claim Updated Reward')
  await expect(row.locator(':scope > td').nth(3)).toHaveText(originalTargets.fr)
  const persisted = await request.get(`${baseURL}${archivePath}`).then(response => response.json())
  expect(persisted).toHaveLength(2)
  expect(persisted.find((item: { language: string }) => item.language === 'en')).toMatchObject({ entry_key: shared.entry_key, source: shared.source, target: 'Claim Updated Reward' })
  expect(persisted.find((item: { language: string }) => item.language === 'fr')).toMatchObject({ entry_key: shared.entry_key, source: shared.source, target: originalTargets.fr })
})

test('user can upload an existing translated workbook and run QA directly', async ({ page, request }) => {
  const translatedWorkbook = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'lws-direct-qa-')), 'translated.xlsx')
  execFileSync(process.env.LWS_E2E_PYTHON || 'python', ['-X', 'utf8', '-c', `
from openpyxl import Workbook
import sys
wb = Workbook()
ws = wb.active
ws.title = "Language"
ws.append(["ID", "cn", "en"])
ws.append([1, "领取奖励", "Claim rewards"])
ws.append([2, "开始游戏", "Start game"])
ws.append([3, "系统错误", "System error"])
ws.append([4, "主线任务", "Main quest"])
ws.append([5, "欢迎回来，{playerName}", "Welcome back, {playerName}"])
wb.save(sys.argv[1])
wb.close()
`, translatedWorkbook])

  const projectName = `E2E Direct QA ${Date.now()}`
  await request.post(`${baseURL}/api/projects`, {
    data: { name: projectName, type: 'QA', description: 'Direct QA e2e' },
  })
  await page.goto(baseURL)
  await page.getByRole('button', { name: projectName }).click()
  await page.getByRole('button', { name: '校对', exact: true }).click()
  await page.locator('label.upload-box', { hasText: '上传译文' }).locator('input[type="file"]').setInputFiles(translatedWorkbook)
  await expect(inlineStatus(page, '已有译文已登记')).toBeVisible({ timeout: 15000 })
  const directQaCreated = page.waitForResponse((response) => response.request().method() === 'POST'
    && new URL(response.url()).pathname === '/api/runs' && response.request().postDataJSON().kind === 'qa')
  await page.getByTestId('run-qa').click()
  const directQaResponse = await directQaCreated
  expect(directQaResponse.ok()).toBeTruthy()
  expect(directQaResponse.request().postDataJSON().translation_task_id).toMatch(/^translation-task-/)
  const directQaRun = await directQaResponse.json()
  expect(directQaRun.metadata.translation_task_id).toBe(directQaResponse.request().postDataJSON().translation_task_id)
  await expect(page.locator('.qa-outcome-panel.ready')).toContainText('QA 已通过', { timeout: 60000 })
  const completedDirectQa = await request.get(`${baseURL}/api/runs/${directQaRun.id}`).then((response) => response.json())
  expect(completedDirectQa.metadata.translation_task_id).toBe(directQaRun.metadata.translation_task_id)
  await page.getByRole('button', { name: '交付', exact: true }).click()
  await expect(page.locator('.delivery-head span', { hasText: /QA-[0-9a-f]{6}/ }).first()).toBeVisible({ timeout: 30000 })
  await page.getByRole('button', { name: '\u751f\u6210\u4ea4\u4ed8\u6587\u4ef6' }).click()
  await expect(inlineStatus(page, '\u6700\u7ec8\u4ea4\u4ed8\u5df2\u751f\u6210\uff1a2 \u4e2a\u6587\u4ef6')).toBeVisible({ timeout: 30000 })
  await expect(page.getByRole('link', { name: '\u4e0b\u8f7d\u6700\u7ec8\u8bd1\u6587' })).toBeVisible()

  await page.getByRole('button', { name: '译文归档', exact: true }).click()
  await expect(page.getByText('项目译文归档')).toBeVisible()
  await expect(page.locator('.translation-archive-table')).toContainText('Claim rewards')
})
