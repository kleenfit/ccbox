'use strict';
// A review baseline, never an allowlist. An installed option grants no bridge permission.
const assert = require('node:assert/strict');
const surface = new Set(['orchestration','repo','worktree','terminal','skills','agent','status','ports','tab']);
function inventory(specs) {
    const pairs = [];
    for (const spec of specs) {
        if (!surface.has(spec.path[0])) continue;
        const flags = [...new Set(spec.allowedFlags)].sort();
        const name = spec.path.join(' ');
        const mode = spec.argumentMode || 'flags';
        const keys = [spec.path, ...(spec.aliases || [])];
        for (const k of keys) {
            const label = k.join(' ');
            assert(!pairs.some(([key]) => key === label), 'duplicate CLI path: ' + label);
            pairs.push([label,[name,mode,flags.join(' ')]]);
        }
    }
    return Object.fromEntries(pairs.sort(([a],[b]) => a < b ? -1 : 1));
}
function diff(before, after) {
    const rows = {added:[], changed:[], removed:[], needsReview:[], retest:[]};
    for (const name of [...new Set([...Object.keys(before),...Object.keys(after)])].sort()) {
        if (!Object.hasOwn(before,name)) rows.added.push(name);
        else if (!Object.hasOwn(after,name)) rows.removed.push(name);
        else if (JSON.stringify(after[name]) === JSON.stringify(before[name])) continue;
        else {
            const [prior, oldMode, a] = before[name], [target, mode, b] = after[name];
            rows.changed.push({name, prior, target, oldMode, mode,
                added: b.split(' ').filter(k => !a.split(' ').includes(k)),
                removed: a.split(' ').filter(k => !b.split(' ').includes(k))});
        }
        rows.needsReview.push(name);
        const topic = name.split(' ')[0];
        rows.retest.push(topic === 'orchestration' ? 'dispatch, native mail, approval, terminal settlement'
                       : topic === 'worktree' || topic === 'repo' ? 'path and identity bindings'
                       : 'host effects, visibility and aliases');
    }
    rows.retest = [...new Set(rows.retest)];
    return rows;
}
module.exports = {inventory,diff};

// Compare trusted local JSON inventories only. Never invoke a CLI or update the baseline.
if (require.main === module) {
    const fs = require('node:fs');
    const baseline = require('./native-contract.json');
    const args = process.argv.slice(2);
    assert(args.length === 1, 'supply --self-test or one reviewed inventory file');
    if (args[0] === '--self-test') {
        const a = inventory([{path:['repo','list'],allowedFlags:['json'],aliases:[['repo','ls']]}]);
        const b = inventory([{path:['repo','list'],allowedFlags:['json','extra']},
                             {path:['agent','show'],allowedFlags:['id']}]);
        const out = diff(a,b);
        assert.deepEqual(out.added,['agent show']);
        assert.deepEqual(out.removed,['repo ls']);
        assert.deepEqual(out.changed[0].added,['extra']);
        assert.equal(out.needsReview.length,3);
        assert.equal(diff(baseline.paths,baseline.paths).needsReview.length,0);
        console.log('PASS local comparison',Object.keys(baseline.paths).length);
    } else {
        const file=fs.lstatSync(args[0]);
        assert(file.isFile() && file.size<=512*1024);
        const next=JSON.parse(fs.readFileSync(args[0],'utf8'));
        assert(next.paths && /^[0-9]+[.][0-9]+[.][0-9]+$/.test(next.version));
        for (const [label,row] of Object.entries(next.paths)) {
            assert(Array.isArray(row) && row.length === 3);
            assert([label,...row].every(v => typeof v === 'string' && /^[0-9A-Za-z _.-]{0,4096}$/.test(v)));
        }
        const report=diff(baseline.paths,next.paths);
        console.log(JSON.stringify({previous:baseline.version,candidate:next.version,...report},null,2));
        if (report.needsReview.length || baseline.version !== next.version) process.exitCode=1;
    }
}
