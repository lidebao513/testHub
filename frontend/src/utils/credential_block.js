/**
 * 「被测环境与凭证」单框输入解析。
 *
 * 把用户粘贴的一整块文本（按行键值 / JSON / 首行裸 URL）解析为既有五个字段，
 * 后端契约保持完全不变；凭证只留在浏览器内存中，不随解析发送、不落库。
 */
const KEY_ALIASES = [
  { field: 'baseUrl', keys: ['被测地址', '地址', 'baseurl', 'base_url', 'url', 'test_url'] },
  { field: 'username', keys: ['登录账号', '账号', '用户名', 'username', 'user', 'login_user'] },
  { field: 'password', keys: ['登录密码', '密码', 'password', 'pwd', 'login_password'] },
  { field: 'otp', keys: ['动态码otp', '动态码', '验证码', 'otp', 'login_otp'] },
  {
    field: 'changedFiles',
    keys: ['变更文件', '变更文件列表', 'changedfiles', 'changed_files', 'files']
  }
]

function normalizeKey(raw) {
  return String(raw || '')
    .trim()
    .toLowerCase()
    .replace(/[\s_-]+/g, '')
}

const KEY_MAP = new Map()
for (const { field, keys } of KEY_ALIASES) {
  for (const key of keys) KEY_MAP.set(normalizeKey(key), field)
}

function splitFiles(value) {
  return String(value || '')
    .split(/[,，;；\n]+/)
    .map((s) => s.trim())
    .filter(Boolean)
}

/**
 * @param {string} raw 单框原始输入
 * @returns {{baseUrl: string, username: string, password: string, otp: string, changedFiles: string}}
 */
export function parseCredentialBlock(raw) {
  const out = { baseUrl: '', username: '', password: '', otp: '', changedFiles: '' }
  const text = String(raw || '').trim()
  if (!text) return out

  // 支持直接粘贴 JSON 对象
  if (text.startsWith('{')) {
    try {
      const obj = JSON.parse(text)
      if (obj && typeof obj === 'object' && !Array.isArray(obj)) {
        for (const { field, keys } of KEY_ALIASES) {
          const hit = keys.find((key) => obj[key] !== undefined && obj[key] !== null)
          if (hit === undefined) continue
          out[field] = Array.isArray(obj[hit]) ? obj[hit].join('\n') : String(obj[hit]).trim()
        }
        return out
      }
    } catch {
      // 非合法 JSON 时回退到按行解析
    }
  }

  const files = []
  let current = ''
  for (const line of text.split(/\r?\n/)) {
    const trimmed = line.trim()
    if (!trimmed) continue
    const match = trimmed.match(/^([^:：=]{1,40})\s*[:：=]\s*(.*)$/)
    if (match) {
      const field = KEY_MAP.get(normalizeKey(match[1]))
      if (field) {
        current = field
        const value = match[2].trim()
        if (field === 'changedFiles') {
          if (value) files.push(...splitFiles(value))
        } else {
          out[field] = value
        }
        continue
      }
    }
    if (current === 'changedFiles') {
      files.push(...splitFiles(trimmed))
    } else if (!out.baseUrl && /^https?:\/\//i.test(trimmed)) {
      out.baseUrl = trimmed
    }
  }
  out.changedFiles = files.join('\n')
  return out
}
