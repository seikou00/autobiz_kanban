const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawnSync} = require('node:child_process');

const collector = path.resolve(__dirname, '../hooks/collect-knowledge.js');

test('deploy_unit 列表和正文共用校验，坏文件不影响其他知识', t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'knowledge-'));
  t.after(() => fs.rmSync(dir, {recursive: true, force: true}));
  const write = (name, data) => fs.writeFileSync(path.join(dir, name), data);
  const service = (name, value) => write(name,
    `---\ntype: Service Knowledge\ndeploy_unit: ${value}\n---\n`);
  write('AGENTS.md', '# 示例');
  write('product.md', '---\ntype: Product Knowledge\n---\n');
  service('single.md', 'U.1');
  service('shared.md', '[U.1, " U.2 ", U.2, 42, null, false, "", {id: U.3}, [U.4]]');
  service('block.md', '\n  - U.2\n  - U.5');
  service('invalid.md', '123');
  service('empty.md', '[]');
  service('broken.md', '[oops');
  service('long.md', '["U.2"]\ndescription: ' + 'x'.repeat(1200));
  // 本地模拟应用类型接口，避免测试依赖内网。
  write('mock.cjs', `
    const {EventEmitter} = require('events');
    require('http').request = (_, callback) => {
      const req = new EventEmitter();
      req.end = () => {
        const res = new EventEmitter();
        callback(res);
        res.emit('data', '{"returnCode":"SUC0000","body":{}}');
        res.emit('end');
      };
      return req;
    };
  `);
  function run(...args) {
    const result = spawnSync(process.execPath,
      ['-r', path.join(dir, 'mock.cjs'), collector, '--knowledgePath', dir, ...args],
      {encoding: 'utf8'});
    assert.equal(result.status, 0, result.stderr);
    const warnings = result.stderr.split('\n');
    for (const [file, value] of [
      ['shared.md', 'deploy_unit[3]=42'], ['invalid.md', 'deploy_unit=123'],
      ['empty.md', 'deploy_unit=[]'], ['broken.md', '[oops']
    ]) {
      assert.equal(warnings.filter(line =>
        line.includes(path.join(dir, file)) && line.includes(value)).length, 1, result.stderr);
    }
    return JSON.parse(result.stdout);
  }
  assert.deepEqual(run('--listDeployUnits').sort(), ['U.1', 'U.2', 'U.5']);
  const files = id => run('--deployUnit', id).fileLists.map(p => path.basename(p)).sort();
  assert.deepEqual(files('U.2'), ['block.md', 'long.md', 'product.md', 'shared.md']);
  assert.deepEqual(files('U.1'), ['product.md', 'shared.md', 'single.md']);
});
