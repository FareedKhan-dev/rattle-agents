// The usual cache key in a JavaScript harness: parse the call, sort every object's keys, write it back.
// Reads one JSON text a line and writes its key a line (race_memo.py, predictions/predictions_d3.md, P10).
const stable = v => Array.isArray(v) ? '[' + v.map(stable).join(',') + ']'
  : v && typeof v === 'object'
    ? '{' + Object.keys(v).sort().map(k => JSON.stringify(k) + ':' + stable(v[k])).join(',') + '}'
    : JSON.stringify(v);
const lines = require('fs').readFileSync(0, 'utf8').split('\n');
lines.pop();
process.stdout.write(lines.map(l => stable(JSON.parse(l)) + '\n').join(''));
