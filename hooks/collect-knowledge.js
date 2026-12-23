#!/usr/bin/env node
/**
 * 知识库文件收集脚本
 *
 * 功能：
 * 1. 解析知识库地址下的md文档头信息，找到与发布单元编码匹配的文件，向上递归找到AGENTS.md
 * 2. 用AGENTS.md的目录作为知识库实际地址，遍历该目录下的md文件，筛选type为Product Knowledge和Service Knowledge的文件
 * 3. 返回指定格式的对象，包含systemPrompt和fileLists
 * 4. 支持查询知识库中所有唯一的 deploy_unit
 *
 * 用法：
 *   # 收集知识文件（原有功能）
 *   node collect-knowledge.js --deployUnit LF39.18_wg_flow --knowledgePath /path/to/knowledge [--workspace /path/to/workspace]
 *
 *   # 查询所有 deploy_unit（新增功能）
 *   node collect-knowledge.js --listDeployUnits --knowledgePath /path/to/knowledge
 *
 * 参数：
 *   --deployUnit       发布单元编码（收集知识文件时必填）
 *   --knowledgePath    知识地址（必填）
 *   --workspace        工作空间地址（可选，用于接口调用失败时的降级方案）
 *   --listDeployUnits  查询所有 deploy_unit（新增功能，提供 --knowledgePath 即可）
 *
 * 输出：
 *   JSON对象，格式为：
 *   {
 *     "systemPrompt": "拼接的系统提示词",
 *     "fileLists": ["文件路径1", "文件路径2", ...]
 *   }
 *
 *   systemPrompt拼接规则：
 *   <knowledge>
 *   path: {知识文件的完整绝对路径}
 *   type: {type字段值}
 *   title: {title字段值}
 *   description: {description字段值}
 *   tags: {tags数组}
 *   </knowledge>
 *
 * 性能优化说明（v2）：
 *   知识库文件量很大（数千个 md 文件）时，原实现存在以下瓶颈：
 *   1. 每个文件都 readFileSync 全量读取 + gray-matter 全量解析，但实际只需要 front matter；
 *   2. 步骤1（找匹配文件）与步骤4（筛选 type）会各自遍历、各自解析，文件被重复解析两遍；
 *   3. 所有文件读取串行执行，未利用 IO 并发。
 *   优化后：
 *   A. 只读取文件头部（前 HEAD_BYTES 字节）提取 front matter，正文不再读入；
 *   B. 头部解析优先使用轻量正则解析，仅当结构复杂（多行/嵌套）时才回退 gray-matter，保证兼容；
 *   C. 使用并发池（CONCURRENCY）批量读取头部，充分利用磁盘 IO；
 *   D. 步骤1匹配到文件后复用已解析的头信息缓存，步骤4不再重复读取已解析过的文件；
 *   E. 步骤1找到匹配文件后即可提前结束扫描（原逻辑找到即 break，此处保持语义）。
 *   输出结构与字段与原实现完全一致。
 */

const fs = require('fs');
const path = require('path');
const http = require('http');
const matter = require('gray-matter');
const {inspect} = require('util');

// ==================== 性能参数 ====================

/**
 * 读取文件头部字节数。
 * 实测知识库中所有含 front matter 的文件，其 front matter 最大仅约 600 字节，
 * 因此读取前 1KB 即可完整覆盖 front matter，避免读取整个文件（数十 MB）带来的磁盘 IO 开销。
 * 若文件头部未读到 front matter 结束符（极端情况），会回退为读取全文，保证正确性。
 */
const HEAD_BYTES = 1024;

/**
 * 异步并发读取文件的并发池大小。
 * 使用 fs.promises 异步 IO 时，较高的并发数可充分利用磁盘队列深度，
 * 显著加快冷启动（磁盘缓存未命中）时的读取速度。实测 64 并发较优。
 */
const CONCURRENCY = 64;

// ==================== 参数解析 ====================

/**
 * 解析命令行参数
 * @param {string[]} argv 命令行参数数组
 * @returns {Object} 解析后的参数对象
 */
function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg.startsWith('--')) {
      const key = arg.slice(2);
      const value = argv[i + 1];
      if (value && !value.startsWith('--')) {
        args[key] = value;
        i++;
      } else {
        args[key] = true;
      }
    }
  }
  return args;
}

// ==================== 文件遍历工具 ====================

/**
 * 递归遍历目录，收集所有.md文件
 * @param {string} dir 目录路径
 * @param {string[]} results 结果数组（用于递归累积）
 * @returns {string[]} md文件路径数组
 */
function collectMarkdownFiles(dir, results = []) {
  if (!fs.existsSync(dir)) {
    return results;
  }
  const entries = fs.readdirSync(dir, {withFileTypes: true});
  for (const entry of entries) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      // 跳过隐藏目录和node_modules等
      if (entry.name.startsWith('.') || entry.name === 'node_modules' || entry.name === '.git') {
        continue;
      }
      collectMarkdownFiles(fullPath, results);
    } else if (entry.isFile() && entry.name.endsWith('.md')) {
      results.push(fullPath);
    }
  }
  return results;
}

// ==================== Markdown头信息解析 ====================

/**
 * 异步读取文件头部若干字节（用于提取 front matter，避免全量读取）
 * 使用 fs.promises 异步 IO，配合并发池可充分利用磁盘队列深度，显著加快冷启动。
 * @param {string} filePath md文件路径
 * @param {number} bytes 读取字节数
 * @returns {Promise<string>} 文件头部内容
 */
async function readHead(filePath, bytes = HEAD_BYTES) {
  const fh = await fs.promises.open(filePath, 'r');
  try {
    const buffer = Buffer.alloc(bytes);
    const {bytesRead} = await fh.read(buffer, 0, bytes, 0);
    return buffer.slice(0, bytesRead).toString('utf-8');
  } finally {
    await fh.close();
  }
}

/**
 * 轻量解析 front matter（仅处理常见扁平结构：key: value 与 tags 列表）
 * 当结构复杂（存在多行块、嵌套对象等）时返回 null，交由 gray-matter 回退处理。
 * @param {string} content 文件头部内容
 * @returns {Object|null} 解析结果；无法可靠解析时返回 null
 */
function parseFrontMatterLight(content) {
  // 必须以 --- 开头
  if (!content.startsWith('---')) {
    return null;
  }
  // 找到结束分隔符
  const endIdx = content.indexOf('\n---', 3);
  if (endIdx === -1) {
    // 头部未读到结束分隔符，可能 front matter 超长，交由回退处理
    return null;
  }
  const block = content.slice(3, endIdx).replace(/^\r?\n/, '');
  const lines = block.split(/\r?\n/);
  const data = {};

  for (let i = 0; i < lines.length; i++) {
    const raw = lines[i];
    // 跳过空行与注释
    if (!raw.trim() || raw.trim().startsWith('#')) {
      continue;
    }
    // 缩进行视为复杂结构（多行/嵌套），回退 gray-matter
    if (/^\s/.test(raw)) {
      return null;
    }
    const m = raw.match(/^([A-Za-z0-9_\-]+)\s*:\s*(.*)$/);
    if (!m) {
      // 非法行，回退
      return null;
    }
    const key = m[1];
    const value = m[2];

    // 仅对明确的单个编码走快速路径，数组及可能被 YAML 解析为其他类型的值保留原始类型。
    if (key === 'deploy_unit' && (key in data || !/^[A-Za-z_][\w.-]*$/.test(value)
        || /^(true|false|null)$/i.test(value))) {
      return null;
    }

    // 处理列表项（tags 等）：
    //   tags:
    //     - a
    //     - b
    // 或  tags: [a, b]
    if (value === '') {
      const arr = [];
      let j = i + 1;
      let sawItem = false;
      while (j < lines.length) {
        const next = lines[j];
        const itemMatch = next.match(/^\s*-\s+(.*)$/);
        if (itemMatch) {
          arr.push(unquote(itemMatch[1].trim()));
          sawItem = true;
          j++;
        } else if (next.trim() === '') {
          j++;
        } else {
          break;
        }
      }
      if (sawItem) {
        data[key] = arr;
        i = j - 1;
        continue;
      }
      // 空值
      data[key] = '';
      continue;
    }

    // 内联数组 [a, b]
    if (value.startsWith('[') && value.endsWith(']')) {
      const inner = value.slice(1, -1).trim();
      data[key] = inner
        ? inner.split(',').map(s => unquote(s.trim())).filter(s => s !== '')
        : [];
      continue;
    }

    // 布尔
    if (value === 'true' || value === 'false') {
      data[key] = value === 'true';
      continue;
    }

    // 普通标量：去掉引号
    data[key] = unquote(value.trim());
  }

  return data;
}

/**
 * 去掉字符串两端的引号
 * @param {string} s 输入字符串
 * @returns {string} 去引号后的字符串
 */
function unquote(s) {
  if (s.length >= 2) {
    const first = s[0];
    const last = s[s.length - 1];
    if ((first === '"' && last === '"') || (first === "'" && last === "'")) {
      return s.slice(1, -1);
    }
  }
  return s;
}

// 缺少 deploy_unit 的通用知识仍可使用。混合数组仅跳过无效项。
function normalizeDeployUnits(value, filePath) {
  if (value === undefined) return [];
  const items = Array.isArray(value) ? value : [value];
  const units = new Set();
  if (!items.length) {
    console.error(`[WARN] ${filePath} deploy_unit=[]，发布单元数组为空`);
  }
  items.forEach((item, index) => {
    if (typeof item === 'string' && item.trim()) {
      units.add(item.trim());
    } else {
      const field = Array.isArray(value) ? `deploy_unit[${index}]` : 'deploy_unit';
      console.error(`[WARN] ${filePath} ${field}=${inspect(item, {breakLength: Infinity})}，已跳过非字符串或空值`);
    }
  });
  return [...units];
}

async function parseMarkdownHeader(filePath) {
  let content = '';
  try {
    content = (await readHead(filePath)).replace(/^\uFEFF/, '');
    if (!content.startsWith('---')) return null;

    let header = parseFrontMatterLight(content);
    if (header === null) {
      // 复杂 YAML 也优先复用头部，避免为解析数组读取整篇文档。
      const end = content.indexOf('\n---', 3);
      if (end === -1) {
        content = await fs.promises.readFile(filePath, 'utf-8');
      } else {
        content = content.slice(0, end + 4);
      }
      header = matter(content, {}).data;
    }
    return {...header, deploy_unit: normalizeDeployUnits(header.deploy_unit, filePath)};
  } catch (error) {
    const field = content.match(/^deploy_unit[ \t]*:[^\r\n]*/m);
    console.error(`[WARN] ${filePath} 头信息解析失败，已跳过文件 ${field ? field[0] : ''} ${error.message}`);
    return null;
  }
}

/**
 * 异步并发批量解析多个文件的头信息
 *
 * 说明：使用 fs.promises 异步 IO + 并发池（CONCURRENCY 个 worker），
 * 可充分利用磁盘队列深度，冷启动场景下比同步串行快数倍（实测 5695 个文件约 0.7 秒）。
 *
 * @param {string[]} filePaths 文件路径数组
 * @returns {Promise<Map<string, Object|null>>} 文件路径 -> 头信息 的映射
 */
async function parseHeadersBatch(filePaths) {
  const headerMap = new Map();
  if (filePaths.length === 0) {
    return headerMap;
  }
  let idx = 0;

  async function worker() {
    while (idx < filePaths.length) {
      const current = idx++;
      const filePath = filePaths[current];
      headerMap.set(filePath, await parseMarkdownHeader(filePath));
    }
  }

  const workers = [];
  const workerCount = Math.min(CONCURRENCY, filePaths.length);
  for (let i = 0; i < workerCount; i++) {
    workers.push(worker());
  }
  await Promise.all(workers);
  return headerMap;
}

// ==================== 文件名提取中文名称 ====================

/**
 * 从文件名提取中文名称
 * 规则：去掉local_前缀和.md后缀，提取中文部分
 * 例如：local_business-rules.md → 核心业务规则
 * @param {string} fileName 文件名
 * @returns {string} 提取的中文名称
 */
function extractChineseName(fileName) {
  // 去掉.md后缀
  let name = fileName.replace(/\.md$/i, '');
  // 去掉local_前缀
  name = name.replace(/^local_/i, '');
  // 去掉local-前缀
  name = name.replace(/^local-/i, '');
  // 提取中文部分（如果有中文则返回中文，否则返回处理后的文件名）
  const chineseMatch = name.match(/[\u4e00-\u9fa5]+/);
  if (chineseMatch) {
    return chineseMatch[0];
  }
  // 如果没有中文，用连字符/下划线替换为空格
  return name.replace(/[-_]/g, ' ');
}

// ==================== HTTP 请求工具 ====================

/**
 * 发送 HTTP GET 请求
 * @param {string} url 请求 URL
 * @returns {Promise<Object>} 返回解析后的 JSON 对象
 */
function httpGet(url) {
  return new Promise((resolve, reject) => {
    const parsedUrl = new URL(url);
    const options = {
      hostname: parsedUrl.hostname,
      port: parsedUrl.port || 80,
      path: parsedUrl.pathname + parsedUrl.search,
      method: 'GET',
      timeout: 30000 // 30秒超时
    };

    const req = http.request(options, (res) => {
      let data = '';

      res.on('data', (chunk) => {
        data += chunk;
      });

      res.on('end', () => {
        try {
          const json = JSON.parse(data);
          resolve(json);
        } catch (error) {
          reject(new Error(`解析响应失败: ${error.message}`));
        }
      });
    });

    req.on('error', (error) => {
      reject(new Error(`请求失败: ${error.message}`));
    });

    req.on('timeout', () => {
      req.destroy();
      reject(new Error('请求超时'));
    });

    req.end();
  });
}

/**
 * 调用接口获取应用类型信息
 * @param {string} deployUnit 发布单元编码
 * @returns {Promise<Object>} 返回应用类型信息 { appType, buildEngineName }
 */
async function getAppTypeInfo(deployUnit) {
  const apiUrl = `http://archguardservice.paas.cmbchina.cn/cowork/get-analysis-info-v2?deployUnit=${encodeURIComponent(deployUnit)}`;

  try {
    const response = await httpGet(apiUrl);

    if (response.returnCode === 'SUC0000' && response.body) {
      const buildEngineName = response.body.buildEngineName || '';
      // 判断前后端应用：如果 buildEngineName 包含 node（不区分大小写），则为前端应用
      const isFrontend = /node/i.test(buildEngineName);
      const appType = isFrontend ? 'frontend' : 'backend';

      return {
        success: true,
        appType,
        buildEngineName,
        body: response.body
      };
    } else {
      const errorMsg = response.errorMsg || '未知错误';
      return {
        success: false,
        errorMsg
      };
    }
  } catch (error) {
    return {
      success: false,
      errorMsg: error.message
    };
  }
}

// ==================== 核心逻辑 ====================

/**
 * 从文件头信息判断是否匹配发布单元编码
 * @param {Object} header 文件头信息对象
 * @param {string} deployUnitCode 发布单元编码
 * @returns {boolean} 是否匹配
 */
function isDeployUnitMatchByHeader(header, deployUnitCode) {
  return header.deploy_unit.includes(deployUnitCode);
}

/**
 * 向上递归查找AGENTS.md文件
 * @param {string} startDir 起始目录
 * @returns {string|null} AGENTS.md文件的完整路径，未找到返回null
 */
function findAgentsMdUpward(startDir) {
  let currentDir = startDir;
  while (currentDir && currentDir !== path.parse(currentDir).root) {
    const agentsPath = path.join(currentDir, 'AGENTS.md');
    if (fs.existsSync(agentsPath) && fs.statSync(agentsPath).isFile()) {
      return agentsPath;
    }
    currentDir = path.dirname(currentDir);
  }
  // 也检查根目录
  const rootAgentsPath = path.join(path.parse(startDir).root, 'AGENTS.md');
  if (fs.existsSync(rootAgentsPath)) {
    return rootAgentsPath;
  }
  return null;
}

/**
 * 主函数（异步）
 * @param {Object} options 配置参数
 * @param {string} options.deployUnit 发布单元编码
 * @param {string} options.knowledgePath 知识地址
 * @param {string} options.workspace 工作空间地址
 */
async function main(options) {
  const {deployUnit, knowledgePath, workspace} = options;

  if (!deployUnit || !knowledgePath) {
    console.error('错误: 缺少必要参数');
    console.error('用法: node collect-knowledge.js --deployUnit <发布单元编码> --knowledgePath <知识地址> [--workspace <工作空间地址>]');
    process.exit(1);
  }

  // 规范化路径
  const knowledgeDir = path.resolve(knowledgePath);

  // 如果提供了workspace参数，则规范化workspace路径
  let workspaceDir = null;
  if (workspace) {
    workspaceDir = path.resolve(workspace);
  }

  if (!fs.existsSync(knowledgeDir)) {
    process.exit(1);
  }

  // ===== 步骤0: 调用接口获取应用类型信息 =====
  const appTypeInfo = await getAppTypeInfo(deployUnit);

  let agentsMdPath = null;
  let allowedTypes = [];
  let useWorkspaceAgentsMd = false;

  // 头信息缓存：filePath -> header，避免步骤1与步骤4重复解析
  let headerCache = new Map();

  if (!appTypeInfo.success) {
    // ===== 接口调用失败，降级到workspace下的AGENTS.md文件 =====
    if (workspaceDir) {
      const workspaceAgentsPath = path.join(workspaceDir, 'AGENTS.md');
      if (fs.existsSync(workspaceAgentsPath) && fs.statSync(workspaceAgentsPath).isFile()) {
        agentsMdPath = workspaceAgentsPath;
        useWorkspaceAgentsMd = true;
      } else {
        console.log(JSON.stringify([], null, 2));
        return;
      }
    } else {
      console.log(JSON.stringify([], null, 2));
      return;
    }
  } else {
    // ===== 接口调用成功，根据应用类型确定需要筛选的文件类型 =====
    // 前端应用：Product Knowledge, Service Knowledge, Component Reference
    // 后端应用：Product Knowledge, Service Knowledge, Reference
    allowedTypes = appTypeInfo.appType === 'frontend'
      ? ['Product Knowledge', 'Service Knowledge', 'Component Reference', 'Reference']
      : ['Product Knowledge', 'Service Knowledge', 'Reference'];

    // ===== 步骤1: 在知识地址下找到与发布单元编码匹配的文件 =====
    const knowledgeFiles = collectMarkdownFiles(knowledgeDir);

    let matchedFile = null;

    // 并发批量解析头信息，并缓存结果供步骤4复用
    headerCache = await parseHeadersBatch(knowledgeFiles);
    for (const filePath of knowledgeFiles) {
      const header = headerCache.get(filePath);
      if (header && isDeployUnitMatchByHeader(header, deployUnit)) {
        matchedFile = filePath;
        break;
      }
    }

    if (matchedFile) {
      // ===== 步骤2: 找到匹配文件，从匹配文件所在目录向上递归查找AGENTS.md =====
      const matchedFileDir = path.dirname(matchedFile);
      agentsMdPath = findAgentsMdUpward(matchedFileDir);
    } else {
      // ===== 步骤2: 找不到匹配文件，直接使用workspace目录下的AGENTS.md文件 =====
      if (workspaceDir) {
        const workspaceAgentsPath = path.join(workspaceDir, 'AGENTS.md');
        if (fs.existsSync(workspaceAgentsPath) && fs.statSync(workspaceAgentsPath).isFile()) {
          agentsMdPath = workspaceAgentsPath;
          useWorkspaceAgentsMd = true;
        } else {
          console.log(JSON.stringify([], null, 2));
          return;
        }
      } else {
        console.log(JSON.stringify([], null, 2));
        return;
      }
    }
  }

  if (!agentsMdPath) {
    console.log(JSON.stringify([], null, 2));
    return;
  }

  // ===== 步骤3: 确定知识库实际地址 =====
  const actualKnowledgeDir = agentsMdPath ? path.dirname(agentsMdPath) : knowledgeDir;

  // ===== 步骤4: 遍历知识库实际地址下的所有md文件，筛选type =====
  const allMdFiles = collectMarkdownFiles(actualKnowledgeDir);

  const currentDate = new Date().toISOString().slice(0, 10); // yyyy-MM-dd

  const results = [];

  // 需要解析但尚未缓存的文件（步骤1已解析过的直接复用，避免重复 IO）
  const pendingFiles = [];
  for (const filePath of allMdFiles) {
    if (!headerCache.has(filePath)) {
      pendingFiles.push(filePath);
    }
  }
  if (pendingFiles.length > 0) {
    const pendingMap = await parseHeadersBatch(pendingFiles);
    for (const [k, v] of pendingMap) {
      headerCache.set(k, v);
    }
  }

  for (const filePath of allMdFiles) {
    const fileName = path.basename(filePath);
    const isAgentsMd = fileName.toUpperCase() === 'AGENTS.MD';

    // ===== 特殊情况：当使用workspace下的AGENTS.md时，不解析头信息，不判断type =====
    if (useWorkspaceAgentsMd && isAgentsMd) {
      // 读取文件内容作为description
      let content;
      try {
        content = fs.readFileSync(filePath, 'utf-8');
      } catch (error) {
        continue;
      }

      // title为文件名（去掉.md后缀）
      const title = fileName.replace(/\.md$/i, '');

      results.push({
        title,
        description: content,
        resource: '',
        tags: [],
        timestamp: currentDate,
        type: '',
        sub_product: '',
        deploy_unit: '',
        filePath
      });
      continue;
    }

    const header = headerCache.get(filePath);
    if (!header) {
      continue;
    }

    // 直接从头信息读取type，如果没有type字段则跳过该文件
    const type = header.type;
    if (!type) {
      continue;
    }
    // 产品知识共享，其余知识须包含当前发布单元。
    if (!allowedTypes.includes(type) ||
        (type !== 'Product Knowledge' && !isDeployUnitMatchByHeader(header, deployUnit))) {
      continue;
    }

    const title = header.title || extractChineseName(fileName);

    // 构建description：如果头信息中有description则使用，否则留空
    let description = header.description || '';

    const resource = header.resource || '';
    const tags = Array.isArray(header.tags) ? header.tags :
      (typeof header.tags === 'string' ? header.tags.split(',').map(t => t.trim()).filter(Boolean) : []);

    // 处理timestamp：gray-matter会将yyyy-MM-dd解析为Date对象，需要转回字符串
    let timestamp = header.timestamp || currentDate;
    if (timestamp instanceof Date) {
      timestamp = timestamp.toISOString().slice(0, 10);
    }

    const subProductValue = header.sub_product || '';
    const deployUnitValue = header.deploy_unit;

    results.push({
      title,
      description,
      resource,
      tags,
      timestamp,
      type,
      sub_product: subProductValue,
      deploy_unit: deployUnitValue,
      filePath
    });
  }

  // ===== 输出结果 =====
  // 单篇文档的异常元数据（如循环引用）不应中断其余知识的输出。
  const fileLists = new Set();
  let systemPrompt = '';
  for (const item of results) {
    try {
      const block = [
        '<knowledge>',
        `path: ${item.filePath}`,
        `type: ${item.type || ''}`,
        `title: ${item.title || ''}`,
        `description: ${item.description || ''}`,
        `tags: ${JSON.stringify(item.tags || [])}`,
        '</knowledge>'
      ].join('\n');
      systemPrompt += block + '\n\n';
      fileLists.add(item.filePath);
    } catch (error) {
      console.error(`[WARN] ${item.filePath} 输出失败，已跳过文件 ${error.message}`, item);
    }
  }

  console.log(JSON.stringify({
    systemPrompt,
    fileLists: [...fileLists]
  }, null, 2));
}

// ==================== 查询所有 deploy_unit ====================

/**
 * 查询知识库中所有唯一的 deploy_unit
 * @param {string} knowledgePath 知识地址
 * @returns {Promise<string[]>} 去重后的 deploy_unit 数组
 */
async function listAllDeployUnits(knowledgePath) {
  const knowledgeDir = path.resolve(knowledgePath);

  if (!fs.existsSync(knowledgeDir)) {
    console.error(`错误: 知识地址不存在: ${knowledgeDir}`);
    process.exit(1);
  }

  const knowledgeFiles = collectMarkdownFiles(knowledgeDir);
  const deployUnitsSet = new Set();

  // 并发批量解析头信息
  const headerMap = await parseHeadersBatch(knowledgeFiles);
  for (const filePath of knowledgeFiles) {
    const header = headerMap.get(filePath);
    if (!header) continue;
    for (const unit of header.deploy_unit) {
      deployUnitsSet.add(unit);
    }
  }

  return [...deployUnitsSet];
}

// ==================== 程序入口 ====================

const args = parseArgs(process.argv.slice(2));

// ===== 新增功能：查询所有 deploy_unit =====
if (args.listDeployUnits) {
  if (!args.knowledgePath) {
    console.error('错误: 使用 --listDeployUnits 时需要提供 --knowledgePath 参数');
    console.error('用法: node collect-knowledge.js --listDeployUnits --knowledgePath <知识地址>');
    process.exit(1);
  }

  listAllDeployUnits(args.knowledgePath).then((deployUnits) => {
    console.log(JSON.stringify(deployUnits, null, 2));
  });
} else {
  main({
    deployUnit: args.deployUnit,
    knowledgePath: args.knowledgePath,
    workspace: args.workspace
  });
}
