import { getQuickJS } from 'quickjs-emscripten'

// Node is only the disposable WASM host. No Node object crosses this boundary.
const MAX_WIRE = 512 * 1024
let input = ''
for await (const chunk of process.stdin) {
  input += chunk.toString('utf8')
  if (Buffer.byteLength(input) > MAX_WIRE) throw new Error('Input limit exceeded')
}
let rt, ctx
try {
  const request = JSON.parse(input)
  const QuickJS = await getQuickJS()
  rt = QuickJS.newRuntime()
  rt.setMemoryLimit(16 * 1024 * 1024)
  rt.setMaxStackSize(256 * 1024)
  const deadline = performance.now() + 100
  rt.setInterruptHandler(() => performance.now() > deadline)
  ctx = rt.newContext()
  const bootstrap = `
    "use strict";
    let {text, state, info, seed} = JSON.parse(${JSON.stringify(JSON.stringify(request))});
    const rolls = [], notifications = [];
    let randomState = seed >>> 0;
    function random() {
      randomState = (Math.imul(randomState, 1664525) + 1013904223) >>> 0;
      return randomState / 4294967296;
    }
    Math.random = random;
    function dice(expression) {
      if (rolls.length >= 64) throw new Error('Roll log limit exceeded');
      const match = /^(\\d{1,2})d(\\d{1,4})([+-]\\d{1,5})?$/i.exec(String(expression));
      if (!match) throw new Error('Use dice notation NdS+M');
      const count = Number(match[1]), sides = Number(match[2]), modifier = Number(match[3] || 0);
      if (count < 1 || count > 20 || sides < 2 || sides > 1000) throw new Error('Dice bounds exceeded');
      const values = Array.from({length: count}, () => 1 + Math.floor(random() * sides));
      const total = values.reduce((a, b) => a + b, modifier);
      rolls.push({expression: String(expression), values, modifier, total});
      return total;
    }
    function getStat(name, fallback = 0) {
      if (!Object.hasOwn(state, 'stats')) state.stats = {};
      return Object.hasOwn(state.stats, name) ? state.stats[name] : fallback;
    }
    function setStat(name, value) {
      if (typeof name !== 'string' || name.length > 100 || ['__proto__','constructor','prototype'].includes(name)) throw new Error('Invalid stat name');
      if (!Number.isFinite(value) || Math.abs(value) > 1e9) throw new Error('Invalid stat value');
      if (!Object.hasOwn(state, 'stats')) state.stats = {};
      Object.defineProperty(state.stats, name, {value, writable:true, enumerable:true, configurable:true});
      return value;
    }
    function changeStat(name, delta, fallback = 0) { return setStat(name, getStat(name, fallback) + delta); }
    function notify(message) {
      if (notifications.length >= 64 || String(message).length > 1024) throw new Error('Notification limit exceeded');
      notifications.push(String(message));
    }
    const mechanics = Object.freeze({dice, roll: dice, getStat, setStat, changeStat, notify});
    Object.freeze(info);
    // Wall-clock time is intentionally not a guest capability.
    globalThis.Date = undefined;
    globalThis.eval = undefined;
  `
  const setup = ctx.evalCode(bootstrap, 'nexus-bootstrap.js')
  if (setup.error) { const err = ctx.dump(setup.error); setup.error.dispose(); throw new Error(err.message) }
  setup.value.dispose()
  const sourceResult = ctx.evalCode(request.source, 'adventure-modifier.js')
  if (sourceResult.error) {
    const err = ctx.dump(sourceResult.error)
    sourceResult.error.dispose()
    throw new Error(`${err?.name || 'ScriptError'}: ${err?.message || String(err)}`)
  }
  ctx.setProp(ctx.global, '__nexusCompletion', sourceResult.value)
  sourceResult.value.dispose()
  const program = `JSON.stringify((() => {
    const result = __nexusCompletion && typeof __nexusCompletion === 'object'
      ? __nexusCompletion : typeof modifier === 'function' ? modifier(text) : {text};
    if (result && typeof result.then === 'function') throw new Error('Async modifiers are unsupported');
    if (!result || typeof result.text !== 'string') throw new Error('Modifier must return {text: string}');
    if (!state || typeof state !== 'object' || Array.isArray(state)) throw new Error('state must be a JSON object');
    return {text: result.text, state, rolls, notifications};
  })())`
  const result = ctx.evalCode(program, 'adventure-modifier.js')
  if (result.error) {
    const err = ctx.dump(result.error)
    result.error.dispose()
    throw new Error(`${err.name || 'ScriptError'}: ${err.message || 'execution failed'}`)
  }
  const output = ctx.getString(result.value)
  result.value.dispose()
  if (Buffer.byteLength(output) > 256 * 1024) throw new Error('Output limit exceeded')
  process.stdout.write(JSON.stringify({ok:true, result:JSON.parse(output)}))
} catch (error) {
  process.stdout.write(JSON.stringify({ok:false, error:String(error.message).slice(0, 1024)}))
} finally {
  ctx?.dispose()
  rt?.dispose()
}
