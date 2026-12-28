// J for Minecraft (Java Edition), v2: orders, task queue, planning, and hazard interrupts.
//
// Usage:  npm install  ->  node j_bot.js     (Core or bridge must be running: python j_core.py)
// PowerShell:  $env:MC_VERSION="1.12.2"; $env:MC_OWNER="YourNickname"; node j_bot.js
// Environment variables (all optional):
//   MC_HOST=localhost  MC_PORT=25565  MC_USERNAME=J  MC_VERSION=1.12.2  MC_OWNER=YourNickname
//
// In-game chat examples: "j chop 10 wood", "j mine stone", "j attack zombies", "j equip armor",
//                        "j status", "j eat", "j follow me", "j stop", "j more" (supports RU/EN).
//
// Planning overview: each order becomes a queued task executed sequentially.
// Before combat J equips armor and weapons; before gathering she selects the best tool.
// Hazards (low health, primed creeper, fire) preempt active tasks with top priority.

const fs = require('fs')
const path = require('path')
const mineflayer = require('mineflayer')
const { pathfinder, Movements, goals } = require('mineflayer-pathfinder')

function loadEnvFile() {
  const envPath = process.env.J_ENV || path.join(__dirname, 'j.env')
  if (!fs.existsSync(envPath)) return
  let lines = []
  try {
    lines = fs.readFileSync(envPath, 'utf8').replace(/^\uFEFF/, '').split(/\r?\n/)
  } catch {
    return
  }
  const seen = new Set()
  for (const raw of lines) {
    const line = raw.trim()
    if (!line || line.startsWith('#') || !line.includes('=')) continue
    const idx = line.indexOf('=')
    const key = line.slice(0, idx).trim()
    let val = line.slice(idx + 1).trim()
    if ((val.startsWith('"') && val.endsWith('"')) || (val.startsWith("'") && val.endsWith("'"))) {
      val = val.slice(1, -1)
    }
    if (!key || seen.has(key)) continue
    seen.add(key)
    if (process.env[key] === undefined) process.env[key] = val
  }
}
loadEnvFile()

const HOST = process.env.MC_HOST || 'localhost'
const PORT = parseInt(process.env.MC_PORT || '25565', 10)
const USERNAME = process.env.MC_USERNAME || 'J'
const VERSION = process.env.MC_VERSION || undefined // undefined = auto-detect
const AUTH = (process.env.MC_AUTH || 'offline').trim() || 'offline'
const SKIN = (process.env.MC_SKIN || '').trim()
const OWNER = process.env.MC_OWNER || null
const AUTO_AI = !/^(0|false|no|off)$/i.test(String(process.env.MC_AUTO_AI ?? '1').trim())
const BRIDGE = (process.env.J_CORE_URL || ('http://127.0.0.1:' + (process.env.J_PORT || '8765'))).replace(/\/+$/, '')
const DATA_DIR = process.env.J_DATA_DIR || __dirname
const PLACES_FILE = process.env.J_PLACES || path.join(DATA_DIR, 'j_places.json')

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const keyOf = (p) => `${p.x},${p.y},${p.z}`

const bot = mineflayer.createBot({ host: HOST, port: PORT, username: USERNAME, version: VERSION, auth: AUTH })
bot.loadPlugin(pathfinder)

// ======================= J Brain (Python) HTTP bridge =======================
async function post(path, payload) {
  try {
    const res = await fetch(BRIDGE + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    return await res.json()
  } catch (err) {
    console.log('[bridge unavailable]', err.message)
    return {}
  }
}

// Rate-limited chat queue (256-char Minecraft limit, anti-spam)
const chatQueue = []
let sending = false
function say(text) {
  for (const line of String(text).split('\n')) {
    for (const chunk of line.match(/.{1,230}/g) || []) chatQueue.push(chunk)
  }
  pump()
}
async function pump() {
  if (sending) return
  sending = true
  while (chatQueue.length) {
    bot.chat(chatQueue.shift())
    await sleep(1200)
  }
  sending = false
}

// Cooldown-throttled events; `data` placeholders are interpolated by J ({have}, {n}, {food}...)
const lastEvent = {}
async function event(type, user = '', cooldownMs = 8000, data = {}) {
  const now = Date.now()
  if (cooldownMs && lastEvent[type] && now - lastEvent[type] < cooldownMs) return
  lastEvent[type] = now
  const res = await post('/event', { type, user, game: 'minecraft', data })
  if (res.reply) say(res.reply)
}

// ======================= inventory and tools =======================
const MATERIAL_RANK = { wooden: 1, leather: 1, golden: 2, gold: 2, chainmail: 3, stone: 3, iron: 4, diamond: 5, netherite: 6 }
const matRank = (name) => MATERIAL_RANK[name.split('_')[0]] || 0

const LOG_RE = /(^|_)log2?$/
const LEAVES_RE = /(^|_)leaves2?$/
const AIR_RE = /^(air|cave_air|void_air)$/
const NEIGHBORS = [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]]

const countItems = (re) =>
  bot.inventory.items().filter((i) => re.test(i.name)).reduce((s, i) => s + i.count, 0)

function bestTool(kind) {
  const re = new RegExp(`_${kind}$`)
  return bot.inventory.items().filter((i) => re.test(i.name)).sort((a, b) => matRank(b.name) - matRank(a.name))[0] || null
}
async function equipTool(kind) {
  const tool = bestTool(kind)
  if (!tool) return false
  if (bot.heldItem && bot.heldItem.name === tool.name) return true
  try { await bot.equip(tool, 'hand'); return true } catch { return false }
}

const ARMOR_PARTS = [
  { re: /_helmet$/, dest: 'head' },
  { re: /_chestplate$/, dest: 'torso' },
  { re: /_leggings$/, dest: 'legs' },
  { re: /_boots$/, dest: 'feet' },
]
// Returns { worn: newly equipped count, had: whether any armor exists in inventory or equipped }
async function equipArmor() {
  let worn = 0
  let had = false
  for (const part of ARMOR_PARTS) {
    const slot = bot.getEquipmentDestSlot(part.dest)
    const current = bot.inventory.slots[slot]
    const best = bot.inventory.items().filter((i) => part.re.test(i.name)).sort((a, b) => matRank(b.name) - matRank(a.name))[0]
    if (current || best) had = true
    if (best && matRank(best.name) > (current ? matRank(current.name) : 0)) {
      try { await bot.equip(best, part.dest); worn++ } catch { /* slot busy or equip failed — continue */ }
    }
  }
  return { worn, had }
}

// ======================= movement =======================
let movements
function goalTimeout(goal, ms) {
  return Promise.race([
    bot.pathfinder.goto(goal),
    sleep(ms).then(() => { throw new Error('timeout') }),
  ])
}
async function goNear(pos, range = 2, ms = 20000) {
  try {
    await goalTimeout(new goals.GoalNear(pos.x, pos.y, pos.z, range), ms)
    return true
  } catch {
    bot.pathfinder.setGoal(null)
    return false
  }
}

// ======================= task queue (scheduler) =======================
const taskQueue = []
let current = null
let running = false

function cancelAll() {
  taskQueue.length = 0
  if (current) current.cancelled = true
  bot.pathfinder.setGoal(null)
  try { bot.stopDigging() } catch { /* not currently digging */ }
  bot.clearControlStates()
}

function submit(actions, username) {
  const busy = running
  let queued = 0
  for (const a of actions) {
    if (a.type === 'stop') { cancelAll(); continue }            // immediate
    if (a.type === 'status') { doStatus(); continue }           // immediate
    taskQueue.push({ ...a, user: username, cancelled: false })
    queued++
  }
  if (busy && queued) event('queued', username, 4000)
  runQueue()
}

async function runQueue() {
  if (running) return
  running = true
  while (taskQueue.length) {
    current = taskQueue.shift()
    try {
      await runTask(current)
    } catch (err) {
      console.log('Task error:', current.type, err.message)
      event('stuck', '', 10000)
    }
    current = null
  }
  running = false
}

async function runTask(t) {
  switch (t.type) {
    case 'follow': return doFollow(t)
    case 'come': return doCome(t)
    case 'chop': return doGather(t, GATHER.chop)
    case 'mine_stone': return doGather(t, GATHER.mine)
    case 'attack': return doAttack(t)
    case 'equip_armor': return doArmor()
    case 'eat': return doEat()
    case 'save_place': return doSavePlace(t)
    case 'goto_place': return doGotoPlace(t)
    case 'list_places': return doListPlaces(t)
    case 'forget_place': return doForgetPlace(t)
    case 'craft': return doCraft(t)
    case 'boat': return doBoatCommand(t)
    case 'solver_scan': return doSolverScan(t)
    case 'solver_holo': return doSolverHolo(t)
    case 'solver_regen': return doSolverRegen()
    case 'solver_shield': return doSolverShield()
    case 'solver_emp': return doSolverEmp(t)
    case 'solver_blink': return doSolverBlink(t)
    case 'solver_shockwave': return doSolverShockwave(t)
    case 'solver_engage': return doSolverEngage(t)
    default: console.log('Unknown task:', t.type)
  }
}

// ======================= basic actions =======================
function doFollow(t) {
  const target = bot.players[t.user]?.entity
  if (!target) return event('no_player', t.user, 0)
  bot.pathfinder.setGoal(new goals.GoalFollow(target, 2), true)
}
async function doCome(t) {
  const target = bot.players[t.user]?.entity
  if (!target) return event('no_player', t.user, 0)
  await goNear(target.position, 1)
}
function doStatus() {
  event('status', '', 0, { hp: Math.round(bot.health), food: Math.round(bot.food) })
}
function doSolverScan(t) {
  const me = bot.entity.position
  let players = 0
  let mobs = 0
  for (const id of Object.keys(bot.entities)) {
    const e = bot.entities[id]
    if (!e || e === bot.entity || !e.position) continue
    if (e.position.distanceTo(me) > 24) continue
    if (e.type === 'player') players++
    else if (HOSTILE.has(e.name)) mobs++
  }
  bot.chat(`[CALLBACK PING] (${Math.round(me.x)}, ${Math.round(me.y)}, ${Math.round(me.z)}): игроков=${players}, враждебных=${mobs}`)
}
function doSolverHolo(t) {
  const me = bot.entity.position
  const lbl = t.label || 'J_DECOY'
  bot.chat(`[HOLOGRAM // ${lbl}] Маяк проекции зафиксирован в (${Math.round(me.x)}, ${Math.round(me.y)}, ${Math.round(me.z)}).`)
}
async function doSolverRegen() {
  await doEat()
  await equipArmor()
  bot.chat(`[SOLVER REGEN] Здоровье=${Math.round(bot.health)}/20, сытость=${Math.round(bot.food)}/20.`)
}
const SOLVER_PROTECTED_NAMES = new Set([
  'cyn', 'син', 'uzi', 'узи', 'doll', 'долл', 'nori', 'нори', 'yeva', 'ева',
  'creator', 'создатель', 'room_admin', 'admin', 'админ',
])
function parseProtectedCsv(val) {
  const out = new Set()
  for (const part of String(val || '').split(',')) {
    const clean = part.trim().toLowerCase().replace(/^mc:/, '')
    if (clean) out.add(clean)
  }
  return out
}
function isProtectedTarget(entity) {
  if (!entity) return false
  if (entity === bot.entity) return true
  const rawName = String(entity.username || entity.name || '').trim().toLowerCase()
  if (!rawName) return false
  if (SOLVER_PROTECTED_NAMES.has(rawName)) return true
  if (OWNER && rawName === String(OWNER).trim().toLowerCase()) return true
  const envLists = [
    process.env.J_OWNERS,
    process.env.J_DEVELOPERS,
    process.env.J_SOLVER_HOSTS,
    process.env.J_ROOM_ADMINS,
  ]
  for (const list of envLists) {
    if (parseProtectedCsv(list).has(rawName)) return true
  }
  return false
}
function safeAttack(target) {
  if (!target) return false
  if (isProtectedTarget(target)) {
    const label = target.username || target.name || 'цель'
    bot.chat(`[FUSE // PROTECTED] Предохранитель заблокировал атаку по ${label}.`)
    return false
  }
  bot.attack(target)
  return true
}

async function doSolverShield() {
  const target = bot.nearestEntity((e) => HOSTILE.has(e.name) && !isProtectedTarget(e) && e.position.distanceTo(bot.entity.position) < 5)
  if (target) {
    try { await bot.lookAt(target.position.offset(0, (target.height || 1.6) * 0.8, 0), true) } catch { /* ignore */ }
    safeAttack(target)
  }
  bot.chat('[SOLVER SHIELD] Защитный глиф-импульс активирован.')
}
function doSolverEmp(t) {
  bot.chat(`[SOLVER EMP] ЭМИ-разряд (R=${t.radius || 8}) активирован. Носители Solver и админ защищены.`)
}
async function doSolverBlink(t) {
  const me = bot.entity.position
  const nx = Math.round(me.x + Number(t.x || 3))
  const ny = Math.round(me.y)
  const nz = Math.round(me.z + Number(t.z || 0))
  bot.chat(`[SOLVER BLINK] Квантовый вектор смещён к (${nx}, ${ny}, ${nz}).`)
}
async function doSolverShockwave(t) {
  const target = bot.nearestEntity((e) => (HOSTILE.has(e.name) || e.type === 'player') && !isProtectedTarget(e) && e.position.distanceTo(bot.entity.position) < 6)
  if (target) {
    try { await bot.lookAt(target.position.offset(0, (target.height || 1.6) * 0.8, 0), true) } catch { /* ignore */ }
    safeAttack(target)
  }
  bot.chat('[SOLVER SHOCKWAVE] Ударная волна выпущена (предохранитель активен).')
}
async function doSolverEngage(t) {
  const want = String(t.target || '').trim().toLowerCase()
  const target = bot.nearestEntity((e) => {
    if (e === bot.entity || !e.position) return false
    const nm = String(e.username || e.name || '').toLowerCase()
    if (want && nm.includes(want)) return true
    return !want && HOSTILE.has(e.name) && e.position.distanceTo(bot.entity.position) < 20
  })
  if (!target) {
    bot.chat('[SOLVER ENGAGE] Подходящая незащищённая цель не найдена.')
    return
  }
  if (isProtectedTarget(target)) {
    const label = target.username || target.name || want
    bot.chat(`[FUSE // PROTECTED] Предохранитель: атака по ${label} запрещена.`)
    return
  }
  await equipArmor()
  if (!(await equipTool('sword'))) await equipTool('axe')
  await fight(t, target)
}
async function doArmor() {
  const { worn, had } = await equipArmor()
  if (worn) return event('armor_done', '', 0, { items: worn })
  return event(had ? 'armor_already' : 'armor_none', '', 0)
}

const FOOD_PREFERENCE = [
  'golden_carrot', 'cooked_beef', 'cooked_porkchop', 'cooked_mutton', 'cooked_salmon', 'cooked_cod', 'cooked_fish',
  'cooked_chicken', 'cooked_rabbit', 'bread', 'baked_potato', 'pumpkin_pie', 'mushroom_stew', 'rabbit_stew',
  'beetroot_soup', 'apple', 'carrot', 'melon_slice', 'melon', 'cookie', 'beef', 'porkchop', 'mutton', 'dried_kelp',
]
function pickFood(preferGoldenApple = false) {
  const inv = bot.inventory.items()
  if (preferGoldenApple) {
    const ga = inv.find((i) => i.name === 'enchanted_golden_apple' || i.name === 'golden_apple')
    if (ga) return ga
  }
  for (const name of FOOD_PREFERENCE) {
    const item = inv.find((i) => i.name === name)
    if (item) return item
  }
  return inv.find((i) => i.name === 'golden_apple' || i.name === 'enchanted_golden_apple') || null
}
async function doEat(preferGoldenApple = false) {
  if (!preferGoldenApple && bot.food >= 20) return event('eat_full', '', 0)
  let ate = 0
  while ((preferGoldenApple ? ate < 1 : bot.food < 18) && ate < 4) {
    const food = pickFood(preferGoldenApple)
    if (!food) break
    try {
      await bot.equip(food, 'hand')
      await bot.consume()
      ate++
    } catch { break }
  }
  if (!ate) return event('eat_none', '', 0)
  event('eat_done', '', 0, { food: Math.round(bot.food) })
}

// ======================= gathering: wood and stone =======================
function nearLeaves(pos) {
  for (let dx = -2; dx <= 2; dx++) for (let dz = -2; dz <= 2; dz++) for (let dy = 0; dy <= 6; dy++) {
    const b = bot.blockAt(pos.offset(dx, dy, dz))
    if (b && LEAVES_RE.test(b.name)) return true
  }
  return false
}
const exposed = (b) => NEIGHBORS.some(([x, y, z]) => {
  const n = bot.blockAt(b.position.offset(x, y, z))
  return n && AIR_RE.test(n.name)
})
const hazardNear = (b) => NEIGHBORS.some(([x, y, z]) => {
  const n = bot.blockAt(b.position.offset(x, y, z))
  return n && /lava/.test(n.name)
}) || /^(gravel|sand)$/.test(bot.blockAt(b.position.offset(0, 1, 0))?.name || '')

const GATHER = {
  chop: {
    prefix: 'chop',
    tool: 'axe',
    needTool: false,
    // Only trees with leaves: avoid breaking player structures and stripped logs
    match: (b) => LOG_RE.test(b.name) && !b.name.startsWith('stripped'),
    accept: (b) => nearLeaves(b.position),
    items: LOG_RE,
  },
  mine: {
    prefix: 'mine',
    tool: 'pickaxe',
    needTool: true,
    // Only exposed blocks without adjacent lava: do not dig tunnels or enter caves
    match: (b) => b.name === 'stone' || b.name === 'cobblestone',
    accept: (b) => {
      const me = bot.entity.position.floored()
      const under = b.position.x === me.x && b.position.z === me.z && b.position.y === me.y - 1
      return !under && exposed(b) && !hazardNear(b)
    },
    items: /^cobblestone$/,
  },
}

function findTarget(cfg, bad) {
  const me = bot.entity.position
  const found = bot.findBlocks({ matching: (b) => b && cfg.match(b), maxDistance: 48, count: 96 })
  const candidates = found.filter((p) => !bad.has(keyOf(p))).sort((a, b) => a.distanceTo(me) - b.distanceTo(me))
  for (const p of candidates) {
    const block = bot.blockAt(p)
    if (block && cfg.accept(block)) return block
    bad.add(keyOf(p))
  }
  return null
}

const isDrop = (e) => e && (e.name === 'item' || e.objectType === 'Item' || e.displayName === 'Item')
async function pickupDrops(t) {
  await sleep(450) // allow drops to settle
  for (let i = 0; i < 4 && !t.cancelled; i++) {
    const drop = bot.nearestEntity((e) => isDrop(e) && e.position.distanceTo(bot.entity.position) < 8)
    if (!drop) return
    await goNear(drop.position, 0.6, 5000)
  }
}

async function doGather(t, cfg) {
  if (cfg.needTool && !bestTool(cfg.tool)) return event(`${cfg.prefix}_no_tool`, '', 0)
  const before = countItems(cfg.items)
  const bad = new Set()
  let gained = 0
  let dug = 0
  let reported = 0
  while (!t.cancelled && gained < t.count) {
    const block = findTarget(cfg, bad)
    if (!block) break
    // Approach within digging reach
    if (!(await goNear(block.position, 3))) { bad.add(keyOf(block.position)); continue }
    if (t.cancelled) break
    const fresh = bot.blockAt(block.position)
    if (!fresh || !cfg.match(fresh) || !bot.canDigBlock(fresh)) { bad.add(keyOf(block.position)); continue }
    await equipTool(cfg.tool)
    try {
      await bot.dig(fresh)
      dug++
    } catch { bad.add(keyOf(block.position)); continue }
    await pickupDrops(t)
    gained = countItems(cfg.items) - before
    if (dug >= 3 && gained === 0) { event('pickup_fail', '', 0); return } // dug blocks but inventory did not gain items
    if (gained - reported >= 4 && gained < t.count) {
      reported = gained
      event(`${cfg.prefix}_progress`, '', 0, { have: gained, n: t.count })
    }
  }
  if (t.cancelled) return
  const end = gained >= t.count ? 'done' : gained > 0 ? 'partial' : 'none'
  event(`${cfg.prefix}_${end}`, '', 0, { have: gained, n: t.count })
}

// ======================= combat =======================
const HOSTILE = new Set([
  'zombie', 'husk', 'drowned', 'zombie_villager', 'skeleton', 'stray', 'bogged', 'wither_skeleton',
  'spider', 'cave_spider', 'witch', 'slime', 'magma_cube', 'pillager', 'vindicator', 'evoker',
  'ravager', 'phantom', 'blaze', 'ghast', 'piglin_brute', 'hoglin', 'zoglin', 'silverfish',
  'endermite', 'breeze', 'creeper',
])
const PASSIVE_FOOD = new Set(['cow', 'pig', 'sheep', 'chicken', 'rabbit', 'mooshroom'])
const WATER_BLOCKS = new Set(['water', 'flowing_water', 'bubble_column'])
const BOAT_ITEM_RE = /(_boat|_raft|^boat)$/
const BOAT_ENTITY_RE = /(boat|raft)/i

let allowSwimNow = false
let pausedTask = null
let aiBusy = false
let lastExplosionAt = 0
const primedCreeperUntil = new Map() // entityId -> timestamp ms

function isWaterBlock(block) {
  return Boolean(block && WATER_BLOCKS.has(block.name))
}

function isEntityInWater(ent) {
  if (!ent?.position) return false
  if (ent.isInWater) return true
  const feet = bot.blockAt(ent.position.floored())
  const below = bot.blockAt(ent.position.offset(0, -0.3, 0).floored())
  return isWaterBlock(feet) || isWaterBlock(below)
}

function isInBoat() {
  return Boolean(bot.vehicle && BOAT_ENTITY_RE.test(bot.vehicle.name || ''))
}

function activeEffectsList() {
  const out = []
  const effs = bot.entity?.effects
  if (!effs) return out
  const regById = bot.registry?.effects || {}
  for (const [key, val] of Object.entries(effs)) {
    const id = Number(val?.id ?? key)
    const name = String(val?.name || regById[id]?.name || '').toLowerCase()
    const duration = val?.duration ?? 1
    if (duration > 0) out.push({ id, name, duration })
  }
  return out
}

function hasWaterBreathingNow() {
  return activeEffectsList().some((e) => e.id === 13 || /water_?breathing/i.test(e.name))
}

function applyWaterMovementPolicy(allowSwim) {
  allowSwimNow = Boolean(allowSwim)
  if (!movements) return
  // Without Water Breathing, forbid pathfinder from routing through water
  movements.liquidCost = allowSwimNow ? 2 : 100000
  if ('canSwim' in movements) movements.canSwim = allowSwimNow
  try { bot.pathfinder.setMovements(movements) } catch { /* ignore */ }
}

function isCreeperIgnited(e) {
  if (!e || e.name !== 'creeper') return false
  if (primedCreeperUntil.has(e.id) && Date.now() < primedCreeperUntil.get(e.id)) return true
  const md = e.metadata || []
  // In MC 1.12-1.21, creeper fuse state (STATE: -1 idle, 1 swelling) is at indices 15..18 with IGNITED (boolean) nearby
  for (const idx of [15, 16, 17, 18, 19]) {
    if (md[idx] === 1 || md[idx] === true) return true
  }
  return false
}

function isPrimedTnt(e) {
  if (!e) return false
  const n = String(e.name || '').toLowerCase()
  return n === 'tnt' || n === 'primed_tnt' || n === 'tnt_minecart'
}

function findBoatItem() {
  return bot.inventory.items().find((i) => BOAT_ITEM_RE.test(i.name)) || null
}

function canCraftBoat() {
  let planks = 0
  let logs = 0
  for (const it of bot.inventory.items()) {
    if (isPlankName(it.name)) planks += it.count
    else if (isLogItemName(it.name)) logs += it.count
  }
  return planks + logs * 4 >= 5
}

function findNearbyBoat(maxDist = 14) {
  if (!bot.entity) return null
  return bot.nearestEntity((e) =>
    e && e !== bot.vehicle && BOAT_ENTITY_RE.test(e.name || '') &&
    e.position.distanceTo(bot.entity.position) <= maxDist
  )
}

function hasBowAndArrows() {
  const inv = bot.inventory.items()
  const bow = inv.find((i) => i.name === 'bow' || i.name === 'crossbow')
  const arrow = inv.find((i) => /arrow$/.test(i.name))
  return Boolean(bow && arrow)
}

function hasShieldItem() {
  const offhand = bot.inventory.slots[45]
  if (offhand && offhand.name === 'shield') return true
  return bot.inventory.items().some((i) => i.name === 'shield')
}

function hasWaterBucketItem() {
  return bot.inventory.items().some((i) => i.name === 'water_bucket')
}

function collectNearbyWaterCells(radius = 8) {
  if (!bot.entity) return []
  const found = bot.findBlocks({ matching: (b) => isWaterBlock(b), maxDistance: radius, count: 24 })
  return found.map((p) => ({ x: p.x, z: p.z }))
}

function isWaterBetween(fromPos, toPos) {
  if (!fromPos || !toPos) return false
  const dx = toPos.x - fromPos.x
  const dz = toPos.z - fromPos.z
  const dist = Math.hypot(dx, dz)
  if (dist < 2.5) return false
  const steps = Math.min(16, Math.ceil(dist))
  let waterHits = 0
  for (let i = 1; i <= steps; i++) {
    const frac = i / steps
    const x = Math.floor(fromPos.x + dx * frac)
    const z = Math.floor(fromPos.z + dz * frac)
    const y = Math.floor(fromPos.y)
    const b0 = bot.blockAt(fromPos.constructor ? new fromPos.constructor(x, y, z) : fromPos.offset(x - Math.floor(fromPos.x), 0, z - Math.floor(fromPos.z)))
    const b1 = bot.blockAt(fromPos.constructor ? new fromPos.constructor(x, y - 1, z) : fromPos.offset(x - Math.floor(fromPos.x), -1, z - Math.floor(fromPos.z)))
    if (isWaterBlock(b0) || isWaterBlock(b1)) waterHits++
  }
  return waterHits >= 2
}

function findNearestDryShore(maxRadius = 14) {
  if (!bot.entity) return null
  const me = bot.entity.position.floored()
  let best = null
  let bestDist = Infinity
  for (let r = 1; r <= maxRadius; r++) {
    for (let dx = -r; dx <= r; dx++) {
      for (let dz = -r; dz <= r; dz++) {
        if (Math.abs(dx) !== r && Math.abs(dz) !== r) continue
        for (let dy = -1; dy <= 3; dy++) {
          const pos = me.offset(dx, dy, dz)
          const floor = bot.blockAt(pos.offset(0, -1, 0))
          const feet = bot.blockAt(pos)
          const head = bot.blockAt(pos.offset(0, 1, 0))
          if (!floor || !feet || !head) continue
          if (floor.boundingBox !== 'block' || isWaterBlock(floor) || /lava/.test(floor.name)) continue
          if (!AIR_RE.test(feet.name) || !AIR_RE.test(head.name)) continue
          const d = bot.entity.position.distanceTo(pos)
          if (d < bestDist) {
            bestDist = d
            best = pos
          }
        }
      }
    }
    if (best) return best
  }
  return null
}

async function doExitWater() {
  const shore = findNearestDryShore(14)
  if (!shore) return
  bot.setControlState('jump', true)
  try {
    await goNear(shore, 1, 8000)
  } finally {
    bot.setControlState('jump', false)
  }
}

async function doBoardBoat(boatId = null) {
  let boat = boatId ? bot.entities[boatId] : null
  if (!boat || !BOAT_ENTITY_RE.test(boat.name || '')) boat = findNearbyBoat(14)
  if (!boat) return false
  if (bot.entity.position.distanceTo(boat.position) > 3.5) {
    await goNear(boat.position, 2.5, 8000)
  }
  try {
    await bot.mount(boat)
    return true
  } catch {
    return false
  }
}

async function doPlaceAndBoardBoat() {
  const boatItem = findBoatItem()
  if (!boatItem || !bot.entity) return false
  const waterBlock = bot.findBlock({ matching: (b) => isWaterBlock(b), maxDistance: 6 })
  if (!waterBlock) return false
  try {
    await bot.equip(boatItem, 'hand')
    await bot.lookAt(waterBlock.position.offset(0.5, 0.9, 0.5), true)
    const Vec3 = bot.entity.position.constructor
    try {
      await bot.placeBlock(waterBlock, new Vec3(0, 1, 0))
    } catch {
      bot.activateItem()
    }
    await sleep(450)
    return await doBoardBoat()
  } catch {
    return false
  }
}

async function doRowBoat(targetPos) {
  if (!isInBoat() || !targetPos || !bot.entity) return
  const me = bot.entity.position
  const dx = targetPos.x - me.x
  const dz = targetPos.z - me.z
  const dist = Math.hypot(dx, dz)
  if (dist <= 3.0) {
    bot.clearControlStates()
    const shore = findNearestDryShore(4)
    if (shore) {
      try { bot.dismount() } catch { /* ignore */ }
      await sleep(250)
      await goNear(shore, 1, 5000)
    }
    return
  }
  try {
    await bot.lookAt(me.offset(dx, 0, dz), true)
  } catch { /* ignore */ }
  bot.setControlState('forward', true)
  await sleep(600)
  bot.setControlState('forward', false)
}

async function doBoatCommand(t) {
  if (t.mode === 'exit') {
    if (isInBoat()) {
      try { bot.dismount() } catch { /* ignore */ }
      await sleep(200)
      if (!allowSwimNow && isEntityInWater(bot.entity)) await doExitWater()
      return event('boat_exit', t.user, 0)
    }
    return event('boat_exit', t.user, 0)
  }
  if (isInBoat()) return event('boat_done', t.user, 0)
  if (await doBoardBoat()) return event('boat_done', t.user, 0)
  if (await doPlaceAndBoardBoat()) return event('boat_done', t.user, 0)
  if (canCraftBoat()) {
    await doCraft({ item: 'boat', count: 1, label: 'лодка', user: t.user, cancelled: false })
    if (await doPlaceAndBoardBoat()) return event('boat_done', t.user, 0)
  }
  return event('boat_none', t.user, 0)
}

async function doRetreatTo(targetPos, useShield = false) {
  if (!targetPos || !bot.entity) return
  if (useShield && hasShieldItem()) {
    const sh = bot.inventory.items().find((i) => i.name === 'shield')
    if (sh) {
      try { await bot.equip(sh, 'off-hand'); bot.activateItem(true) } catch { /* ignore */ }
    }
  }
  bot.setControlState('sprint', true)
  try {
    await goNear(targetPos, 1.8, 6000)
  } finally {
    bot.setControlState('sprint', false)
    if (useShield) {
      try { bot.deactivateItem() } catch { /* ignore */ }
    }
  }
}

async function doRangedAttack(target) {
  if (!target || !bot.entities[target.id] || isProtectedTarget(target)) return false
  const bow = bot.inventory.items().find((i) => i.name === 'bow' || i.name === 'crossbow')
  if (!bow) return false
  try {
    await bot.equip(bow, 'hand')
    await bot.lookAt(target.position.offset(0, (target.height || 1.6) * 0.6, 0), true)
    bot.activateItem()
    await sleep(bow.name === 'crossbow' ? 1250 : 950)
    bot.deactivateItem()
    return true
  } catch {
    return false
  }
}

async function fight(t, target, kiteCreeper = false) {
  bot.pathfinder.setGoal(new goals.GoalFollow(target, 2), true)
  const start = Date.now()
  while (!t.cancelled && bot.entities[target.id] && target.isValid !== false && Date.now() - start < 20000) {
    if (bot.health <= 6) break
    if (!allowSwimNow && isEntityInWater(target)) break
    if (target.name === 'creeper' && isCreeperIgnited(target)) break
    const dist = bot.entity.position.distanceTo(target.position)
    if (dist < 3.2) {
      if (isProtectedTarget(target)) {
        bot.chat('[FUSE // PROTECTED] Бой остановлен предохранителем.')
        break
      }
      try { await bot.lookAt(target.position.offset(0, (target.height || 1.6) * 0.8, 0), true) } catch { /* target vanished */ }
      if (!safeAttack(target)) break
      if (kiteCreeper || target.name === 'creeper') {
        bot.setControlState('back', true)
        await sleep(380)
        bot.setControlState('back', false)
      } else {
        await sleep(650)
      }
    } else {
      await sleep(150)
    }
  }
  bot.pathfinder.setGoal(null)
  return !bot.entities[target.id] || target.isValid === false
}

async function doAttack(t) {
  await equipArmor()
  if (!(await equipTool('sword'))) await equipTool('axe')
  const allowed = t.targets && t.targets.length ? new Set(t.targets) : HOSTILE
  let kills = 0
  const started = Date.now()
  while (!t.cancelled && Date.now() - started < 120000) {
    if (bot.health <= 6) { event('attack_retreat', '', 0); break }
    const target = bot.nearestEntity((e) =>
      allowed.has(e.name) &&
      !isProtectedTarget(e) &&
      e.position.distanceTo(bot.entity.position) < 24 &&
      (allowSwimNow || !isEntityInWater(e)) &&
      !isCreeperIgnited(e)
    )
    if (!target) break
    if (await fight(t, target, target.name === 'creeper')) kills++
  }
  if (t.cancelled) return
  event(kills ? 'attack_done' : 'attack_none', '', 0, { kills })
}

// ======================= saved places (waypoints) =======================
function normalizePlaceKey(name) {
  return String(name || '').trim().toLowerCase().replace(/ё/g, 'е')
}

const PLACE_KEY_ALIASES = {
  home: 'дом',
  домой: 'дом',
  дом: 'home',
  base: 'база',
  база: 'base',
  spawn: 'спавн',
  спавн: 'spawn',
  death: 'смерть',
  смерть: 'death',
}

function loadPlaces() {
  try {
    if (!fs.existsSync(PLACES_FILE)) return {}
    const raw = fs.readFileSync(PLACES_FILE, 'utf8').replace(/^\uFEFF/, '')
    const parsed = JSON.parse(raw || '{}')
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {}
  } catch (err) {
    console.log('[places] read error:', err.message)
    return {}
  }
}

function savePlaces(places) {
  const dir = path.dirname(PLACES_FILE)
  fs.mkdirSync(dir, { recursive: true })
  const tmp = `${PLACES_FILE}.tmp`
  const payload = JSON.stringify(places, null, 2)
  fs.writeFileSync(tmp, payload, 'utf8')
  for (let i = 0; i < 3; i++) {
    try {
      fs.renameSync(tmp, PLACES_FILE)
      return
    } catch (err) {
      if (i === 2) {
        fs.writeFileSync(PLACES_FILE, payload, 'utf8')
        try { fs.unlinkSync(tmp) } catch { /* ignore */ }
      }
    }
  }
}

function resolvePlaceEntry(places, rawName) {
  const k = normalizePlaceKey(rawName)
  if (!k) return null
  if (places[k]) return { key: k, entry: places[k] }
  const alias = PLACE_KEY_ALIASES[k]
  if (alias && places[alias]) return { key: alias, entry: places[alias] }
  for (const [pk, val] of Object.entries(places)) {
    if (normalizePlaceKey(val?.name) === k) return { key: pk, entry: val }
  }
  const stem = (s) => (s.length >= 4 && /[аяуеиоы]$/.test(s) ? s.slice(0, -1) : s)
  const kStem = stem(k)
  for (const [pk, val] of Object.entries(places)) {
    const pStem = stem(pk)
    if (pStem === kStem || (pStem.length >= 4 && kStem.length >= 4 && pStem.slice(0, 4) === kStem.slice(0, 4))) {
      return { key: pk, entry: val }
    }
  }
  return null
}

function upsertPlace(rawName, pos, dimension) {
  const displayName = String(rawName || '').trim() || 'дом'
  const k = normalizePlaceKey(displayName)
  const places = loadPlaces()
  const entry = {
    name: displayName,
    x: Math.round(pos.x),
    y: Math.round(pos.y),
    z: Math.round(pos.z),
    dimension: dimension || bot.game?.dimension || 'overworld',
    updatedAt: new Date().toISOString(),
  }
  places[k] = entry
  savePlaces(places)
  return entry
}

async function doSavePlace(t) {
  if (!bot.entity) return
  const entry = upsertPlace(t.place || 'дом', bot.entity.position)
  return event('place_saved', t.user, 0, {
    place: entry.name,
    pos: `${entry.x}, ${entry.y}, ${entry.z}`,
  })
}

async function doListPlaces(t) {
  const entries = Object.values(loadPlaces())
  if (!entries.length) return event('place_empty', t.user, 0)
  return event('place_list', t.user, 0, { places: entries.map((e) => e.name).join(', ') })
}

async function doForgetPlace(t) {
  const places = loadPlaces()
  const found = resolvePlaceEntry(places, t.place)
  if (!found) return event('place_not_found', t.user, 0, { place: t.place || '' })
  delete places[found.key]
  savePlaces(places)
  return event('place_deleted', t.user, 0, { place: found.entry?.name || t.place })
}

async function doGotoPlace(t) {
  const found = resolvePlaceEntry(loadPlaces(), t.place)
  if (!found) return event('place_not_found', t.user, 0, { place: t.place || '' })
  const target = found.entry
  if (target.dimension && bot.game?.dimension && target.dimension !== bot.game.dimension) {
    return event('place_not_found', t.user, 0, { place: target.name })
  }
  const distTo = (a, b) => Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z)
  let stalledSteps = 0
  while (!t.cancelled && bot.entity) {
    const me = bot.entity.position
    const dist = distTo(me, target)
    if (dist <= 3.5) {
      return event('place_reached', t.user, 0, { place: target.name })
    }
    let step = target
    let stepRange = 2
    if (dist > 64) {
      const scale = 48 / dist
      step = {
        x: Math.round(me.x + (target.x - me.x) * scale),
        y: Math.round(me.y + (target.y - me.y) * scale),
        z: Math.round(me.z + (target.z - me.z) * scale),
      }
      stepRange = 6
    }
    const ok = await goNear(step, stepRange, 20000)
    if (t.cancelled || !bot.entity) return
    if (distTo(bot.entity.position, target) <= 3.5) {
      return event('place_reached', t.user, 0, { place: target.name })
    }
    const progressed = distTo(bot.entity.position, target) < dist - 2
    if (!ok && !progressed) {
      stalledSteps++
      if (dist <= 64 || stalledSteps >= 2) {
        return event('stuck', t.user, 5000)
      }
    } else {
      stalledSteps = 0
    }
  }
}

// ======================= crafting =======================
const isPlankName = (name) => name === 'planks' || /_planks$/.test(name || '')
const isLogItemName = (name) => /(^|_)(log2?|stem|hyphae)$/.test(name || '') && !String(name || '').startsWith('stripped_')

const TIER_LABELS = {
  diamond: { m: 'алмазный', f: 'алмазная' },
  iron: { m: 'железный', f: 'железная' },
  stone: { m: 'каменный', f: 'каменная' },
  wooden: { m: 'деревянный', f: 'деревянная' },
  golden: { m: 'золотой', f: 'золотая' },
}
const TOOL_LABELS = {
  pickaxe: ['кирка', 'f'],
  axe: ['топор', 'm'],
  sword: ['меч', 'm'],
  shovel: ['лопата', 'f'],
}

function resolveCraftCandidates(itemKey, fallbackLabel) {
  const itemsByName = bot.registry?.itemsByName || {}
  const out = []
  const pushIfKnown = (name, label) => {
    if (itemsByName[name]) out.push({ name, id: itemsByName[name].id, label })
  }
  if (TOOL_LABELS[itemKey]) {
    const [baseName, g] = TOOL_LABELS[itemKey]
    for (const tier of ['diamond', 'iron', 'stone', 'wooden']) {
      pushIfKnown(`${tier}_${itemKey}`, `${TIER_LABELS[tier][g]} ${baseName}`)
    }
    return out
  }
  if (itemKey === 'planks') {
    const seen = new Set()
    for (const inv of bot.inventory.items()) {
      if (!isLogItemName(inv.name)) continue
      const m = inv.name.match(/^(.+)_(log|stem|hyphae)$/)
      const cand = m ? `${m[1]}_planks` : 'planks'
      if (itemsByName[cand] && !seen.has(cand)) {
        seen.add(cand)
        pushIfKnown(cand, fallbackLabel || 'доски')
      }
    }
    for (const cand of ['oak_planks', 'planks', 'spruce_planks', 'birch_planks', 'jungle_planks', 'acacia_planks', 'dark_oak_planks']) {
      if (itemsByName[cand] && !seen.has(cand)) {
        seen.add(cand)
        pushIfKnown(cand, fallbackLabel || 'доски')
      }
    }
    return out
  }
  if (itemKey === 'bed') {
    const seen = new Set()
    for (const inv of bot.inventory.items()) {
      const m = inv.name.match(/^(.+)_wool$/)
      if (m) {
        const cand = `${m[1]}_bed`
        if (itemsByName[cand] && !seen.has(cand)) {
          seen.add(cand)
          pushIfKnown(cand, fallbackLabel || 'кровать')
        }
      }
    }
    for (const cand of ['bed', 'white_bed', 'red_bed', 'black_bed', 'blue_bed', 'green_bed', 'yellow_bed']) {
      if (itemsByName[cand] && !seen.has(cand)) {
        seen.add(cand)
        pushIfKnown(cand, fallbackLabel || 'кровать')
      }
    }
    return out
  }
  if (itemKey === 'boat') {
    const seen = new Set()
    for (const inv of bot.inventory.items()) {
      const m = inv.name.match(/^(.+)_planks$/)
      if (m) {
        const cand = m[1] === 'bamboo' ? 'bamboo_raft' : `${m[1]}_boat`
        if (itemsByName[cand] && !seen.has(cand)) {
          seen.add(cand)
          pushIfKnown(cand, fallbackLabel || 'лодка')
        }
      }
    }
    for (const cand of ['oak_boat', 'spruce_boat', 'birch_boat', 'jungle_boat', 'acacia_boat', 'dark_oak_boat', 'mangrove_boat', 'cherry_boat', 'bamboo_raft', 'boat']) {
      if (itemsByName[cand] && !seen.has(cand)) {
        seen.add(cand)
        pushIfKnown(cand, fallbackLabel || 'лодка')
      }
    }
    return out
  }
  pushIfKnown(itemKey, fallbackLabel || itemKey)
  return out
}

function findNearbyCraftingTable() {
  return bot.findBlock({ matching: (b) => b && b.name === 'crafting_table', maxDistance: 16 })
}

function logMatchesPlank(logItem, plankName, plankMeta) {
  if (plankName === 'planks') {
    if (plankMeta == null) return true
    if (logItem.name === 'log') return logItem.metadata === plankMeta
    if (logItem.name === 'log2') return 4 + logItem.metadata === plankMeta
    return false
  }
  const woodPrefix = plankName.replace(/_planks$/, '')
  return logItem.name === `${woodPrefix}_log` || logItem.name === `${woodPrefix}_stem` || logItem.name === `${woodPrefix}_hyphae`
}

function simulateRecipePlan(recipe, craftCount) {
  const pool = bot.inventory.items().map((it) => ({
    id: it.type,
    name: it.name,
    metadata: it.metadata,
    count: it.count,
  }))
  const consumeExact = (id, meta, need) => {
    let left = need
    for (const p of pool) {
      if (p.id === id && (meta == null || p.metadata === meta) && p.count > 0) {
        const take = Math.min(p.count, left)
        p.count -= take
        left -= take
        if (left === 0) break
      }
    }
    return need - left
  }
  const consumeAnyPlanks = (need) => {
    let left = need
    for (const p of pool) {
      if (isPlankName(p.name) && p.count > 0) {
        const take = Math.min(p.count, left)
        p.count -= take
        left -= take
        if (left === 0) break
      }
    }
    return need - left
  }
  const convertLogsForPlanks = (plankName, plankMeta, needPlanks) => {
    let produced = 0
    for (const p of pool) {
      if (!isLogItemName(p.name) || p.count <= 0) continue
      if (plankName && !logMatchesPlank(p, plankName, plankMeta)) continue
      const logsNeeded = Math.min(p.count, Math.ceil((needPlanks - produced) / 4))
      if (logsNeeded <= 0) continue
      p.count -= logsNeeded
      produced += logsNeeded * 4
      if (produced >= needPlanks) break
    }
    if (produced > needPlanks) {
      // Keep surplus planks in the simulated pool for downstream ingredients
      const plankItem = bot.registry?.itemsByName?.[plankName || 'oak_planks'] || bot.registry?.itemsByName?.planks
      if (plankItem) {
        pool.push({ id: plankItem.id, name: plankItem.name, metadata: plankMeta ?? 0, count: produced - needPlanks })
      }
    }
    return produced
  }

  let plankCraftsNeeded = 0
  let stickCraftsNeeded = 0
  for (const d of recipe.delta || []) {
    if (d.count >= 0) continue
    const need = -d.count * craftCount
    const got = consumeExact(d.id, d.metadata, need)
    let deficit = need - got
    if (deficit <= 0) continue

    const itemName = bot.registry?.items?.[d.id]?.name || ''
    if (itemName === 'stick') {
      const batches = Math.ceil(deficit / 4)
      stickCraftsNeeded += batches
      const planksNeed = batches * 2
      const fromInvPlanks = consumeAnyPlanks(planksNeed)
      const remPlanks = planksNeed - fromInvPlanks
      if (remPlanks > 0) {
        const logBatches = Math.ceil(remPlanks / 4)
        const gotPlanks = convertLogsForPlanks(null, null, remPlanks)
        if (gotPlanks < remPlanks) return null
        plankCraftsNeeded += logBatches
      }
    } else if (isPlankName(itemName)) {
      const gotPlanks = convertLogsForPlanks(itemName, d.metadata, deficit)
      if (gotPlanks < deficit) return null
      plankCraftsNeeded += Math.ceil(deficit / 4)
    } else {
      return null
    }
  }

  let needTableCraft = false
  if (recipe.requiresTable) {
    const nearby = findNearbyCraftingTable()
    const tableItem = bot.registry?.itemsByName?.crafting_table
    const hasTableInv = tableItem ? consumeExact(tableItem.id, null, 1) > 0 : false
    if (!nearby && !hasTableInv) {
      const fromPlanks = consumeAnyPlanks(4)
      const rem = 4 - fromPlanks
      if (rem > 0) {
        const gotPlanks = convertLogsForPlanks(null, null, rem)
        if (gotPlanks < rem) return null
        plankCraftsNeeded += Math.ceil(rem / 4)
      }
      needTableCraft = true
    }
  }

  return { plankCraftsNeeded, stickCraftsNeeded, needTableCraft }
}

async function craftPlanksFromLogs(neededCount, preferredPlankId = null, preferredMeta = null) {
  let crafted = 0
  const itemsByName = bot.registry?.itemsByName || {}
  const prefName = preferredPlankId ? (bot.registry?.items?.[preferredPlankId]?.name || '') : ''
  while (crafted < neededCount) {
    const logItem = bot.inventory.items().find((it) =>
      isLogItemName(it.name) && (!prefName || logMatchesPlank(it, prefName, preferredMeta))
    )
    if (!logItem) break
    let plankId = preferredPlankId
    let plankMeta = preferredMeta
    if (!plankId) {
      if (itemsByName.planks) {
        plankId = itemsByName.planks.id
        plankMeta = logItem.name === 'log2' ? 4 + logItem.metadata : logItem.metadata
      } else {
        const m = logItem.name.match(/^(.+)_(log|stem|hyphae)$/)
        const pName = m ? `${m[1]}_planks` : 'oak_planks'
        plankId = itemsByName[pName]?.id
        plankMeta = null
      }
    }
    if (!plankId) break
    const recipes = bot.recipesFor(plankId, plankMeta, 1, null)
    if (!recipes.length) break
    await bot.craft(recipes[0], 1, null)
    crafted += recipes[0].result?.count || 4
  }
  return crafted
}

async function craftSticksFromPlanks(neededCount) {
  const stickId = bot.registry?.itemsByName?.stick?.id
  if (!stickId) return 0
  let crafted = 0
  while (crafted < neededCount) {
    let recipes = bot.recipesFor(stickId, null, 1, null)
    if (!recipes.length) {
      const gotPlanks = await craftPlanksFromLogs(2)
      if (!gotPlanks) break
      recipes = bot.recipesFor(stickId, null, 1, null)
    }
    if (!recipes.length) break
    await bot.craft(recipes[0], 1, null)
    crafted += recipes[0].result?.count || 4
  }
  return crafted
}

async function placeCraftingTableNearBot() {
  const tableInv = bot.inventory.items().find((i) => i.name === 'crafting_table')
  if (!tableInv || !bot.entity) return null
  const me = bot.entity.position.floored()
  const Vec3 = bot.entity.position.constructor
  const candidates = []
  for (let dx = -3; dx <= 3; dx++) {
    for (let dz = -3; dz <= 3; dz++) {
      for (let dy = -1; dy <= 1; dy++) {
        if (dx === 0 && dz === 0 && (dy === 0 || dy === 1)) continue
        const targetPos = me.offset(dx, dy, dz)
        const dist = bot.entity.position.distanceTo(targetPos)
        if (dist < 1.3 || dist > 4.2) continue
        candidates.push({ pos: targetPos, dist })
      }
    }
  }
  candidates.sort((a, b) => a.dist - b.dist)
  for (const c of candidates) {
    const air = bot.blockAt(c.pos)
    const below = bot.blockAt(c.pos.offset(0, -1, 0))
    if (!air || !below || !AIR_RE.test(air.name) || below.boundingBox !== 'block') continue
    try {
      await bot.equip(tableInv, 'hand')
      await bot.placeBlock(below, new Vec3(0, 1, 0))
      const placed = bot.blockAt(c.pos)
      if (placed && placed.name === 'crafting_table') return placed
    } catch { /* try next neighboring cell */ }
  }
  return null
}

async function ensureCraftingTable() {
  const existing = findNearbyCraftingTable()
  if (existing) return { block: existing, reason: null }
  const tableId = bot.registry?.itemsByName?.crafting_table?.id
  if (!tableId) return { block: null, reason: 'no_table' }
  if (!bot.inventory.items().some((i) => i.name === 'crafting_table')) {
    let recipes = bot.recipesFor(tableId, null, 1, null)
    if (!recipes.length) {
      await craftPlanksFromLogs(4)
      recipes = bot.recipesFor(tableId, null, 1, null)
    }
    if (!recipes.length) return { block: null, reason: 'no_materials' }
    await bot.craft(recipes[0], 1, null)
  }
  const placed = await placeCraftingTableNearBot()
  if (!placed) return { block: null, reason: 'no_table' }
  return { block: placed, reason: null }
}

async function prepareRecipeMaterials(recipe, craftCount) {
  for (const d of recipe.delta || []) {
    if (d.count >= 0) continue
    const need = -d.count * craftCount
    const have = bot.inventory.count(d.id, d.metadata)
    if (have >= need) continue
    const itemName = bot.registry?.items?.[d.id]?.name || ''
    if (isPlankName(itemName)) {
      await craftPlanksFromLogs(need - have, d.id, d.metadata)
    } else if (itemName === 'stick') {
      await craftSticksFromPlanks(need - have)
    }
  }
}

async function doCraft(t) {
  const wantedCount = Math.max(1, Number(t.count) || 1)
  const candidates = resolveCraftCandidates(t.item, t.label)
  if (!candidates.length) {
    return event('craft_unknown', t.user, 0, { item: t.label || t.item })
  }

  let chosen = null
  let sawRecipe = false
  for (const cand of candidates) {
    const allRecipes = bot.recipesAll(cand.id, null, true)
    if (!allRecipes.length) continue
    sawRecipe = true
    for (const recipe of allRecipes) {
      const craftCount = Math.ceil(wantedCount / (recipe.result?.count || 1))
      const plan = simulateRecipePlan(recipe, craftCount)
      if (plan) {
        chosen = { cand, recipe, craftCount, plan }
        break
      }
    }
    if (chosen) break
  }

  if (!sawRecipe) {
    return event('craft_unknown', t.user, 0, { item: t.label || t.item })
  }
  if (!chosen) {
    return event('craft_no_materials', t.user, 0, { item: t.label || t.item })
  }

  const { cand, recipe, craftCount } = chosen
  try {
    await prepareRecipeMaterials(recipe, craftCount)
    if (t.cancelled) return
    let tableBlock = null
    if (recipe.requiresTable) {
      const tbl = await ensureCraftingTable()
      if (!tbl.block) {
        return event(tbl.reason === 'no_materials' ? 'craft_no_materials' : 'craft_no_table', t.user, 0, { item: cand.label })
      }
      tableBlock = tbl.block
      await goNear(tableBlock.position, 3, 15000)
      if (t.cancelled) return
    }
    const direct = bot.recipesFor(cand.id, null, wantedCount, tableBlock || null)
    const activeRecipe = direct[0] || recipe
    await bot.craft(activeRecipe, craftCount, tableBlock || null)
    const totalOut = craftCount * (activeRecipe.result?.count || 1)
    return event('craft_done', t.user, 0, { item: cand.label, count: totalOut })
  } catch (err) {
    console.log('[craft]', err.message)
    const missingTable = recipe.requiresTable && !findNearbyCraftingTable()
    return event(missingTable ? 'craft_no_table' : 'craft_no_materials', t.user, 0, { item: cand.label })
  }
}

// ======================= autonomous Python AI (j_mc_ai.py) =======================
function buildWorldSnapshot() {
  const me = bot.entity.position
  const ownerEnt = OWNER ? bot.players[OWNER]?.entity : Object.values(bot.players).find((pl) => pl.username !== bot.username && pl.entity)?.entity
  const hostiles = []
  const primedTnt = []
  const passives = []

  for (const e of Object.values(bot.entities)) {
    if (!e || e === bot.entity || !e.position) continue
    const dist = me.distanceTo(e.position)
    if (dist > 26) continue
    const name = String(e.name || '').toLowerCase()
    if (isPrimedTnt(e)) {
      primedTnt.push({ id: e.id, name, pos: { x: e.position.x, y: e.position.y, z: e.position.z }, dist })
    } else if (HOSTILE.has(name) && !isProtectedTarget(e)) {
      hostiles.push({
        id: e.id,
        name,
        pos: { x: e.position.x, y: e.position.y, z: e.position.z },
        dist,
        in_water: isEntityInWater(e),
        ignited: isCreeperIgnited(e),
      })
    } else if (PASSIVE_FOOD.has(name)) {
      passives.push({
        id: e.id,
        name,
        pos: { x: e.position.x, y: e.position.y, z: e.position.z },
        dist,
        in_water: isEntityInWater(e),
      })
    }
  }

  const feetBlock = bot.blockAt(me.floored())
  const headBlock = bot.blockAt(me.offset(0, 1.5, 0).floored())
  const nearbyBoat = findNearbyBoat(14)
  const needCross = Boolean(
    ownerEnt &&
    ((current && (current.type === 'follow' || current.type === 'come')) || isInBoat()) &&
    isWaterBetween(me, ownerEnt.position)
  )

  return {
    hp: Number(bot.health ?? 20),
    max_hp: 20,
    food: Number(bot.food ?? 20),
    oxygen: Number(bot.oxygenLevel ?? 20),
    pos: { x: me.x, y: me.y, z: me.z },
    is_burning: (Number(bot.entity.metadata?.[0] ?? 0) & 0x01) === 1,
    in_lava: Boolean(bot.entity.isInLava || /lava/.test(feetBlock?.name || '')),
    suffocating: Boolean(headBlock && headBlock.boundingBox === 'block'),
    falling_void: me.y < -64,
    in_water: isEntityInWater(bot.entity),
    in_boat: isInBoat(),
    water_crossing_needed: needCross,
    effects: activeEffectsList(),
    is_raining: Boolean(bot.isRaining),
    is_thundering: Number(bot.thunderState ?? 0) > 0,
    explosion_heard: Date.now() - lastExplosionAt < 2500,
    has_food: Boolean(pickFood(false)),
    has_golden_apple: Boolean(bot.inventory.items().some((i) => i.name === 'golden_apple' || i.name === 'enchanted_golden_apple')),
    has_boat_item: Boolean(findBoatItem()),
    can_craft_boat: canCraftBoat(),
    has_bow_and_arrows: hasBowAndArrows(),
    has_shield: hasShieldItem(),
    has_water_bucket: hasWaterBucketItem(),
    nearby_boat: nearbyBoat ? { id: nearbyBoat.id, pos: { x: nearbyBoat.position.x, y: nearbyBoat.position.y, z: nearbyBoat.position.z }, dist: me.distanceTo(nearbyBoat.position) } : null,
    water_cells: collectNearbyWaterCells(8),
    hostiles,
    primed_tnt: primedTnt,
    passive_mobs: passives,
    owner: ownerEnt ? { name: ownerEnt.username || OWNER || '', pos: { x: ownerEnt.position.x, y: ownerEnt.position.y, z: ownerEnt.position.z }, dist: me.distanceTo(ownerEnt.position) } : null,
    current_task: current?.type || '',
    lang: 'ru',
  }
}

async function executePythonDecision(dec) {
  if (!dec || typeof dec !== 'object') return
  if (dec.movement_policy) applyWaterMovementPolicy(dec.movement_policy.allow_swim)
  if (dec.reply) say(dec.reply)

  if (dec.interrupt_task && current) {
    if (!pausedTask && ['follow', 'chop', 'mine_stone', 'goto_place'].includes(current.type)) {
      pausedTask = { ...current, cancelled: false }
    }
    cancelAll()
  }

  const actions = Array.isArray(dec.actions) ? dec.actions : []
  for (const act of actions) {
    if (!bot.entity) break
    switch (act.type) {
      case 'equip_armor':
        await equipArmor()
        break
      case 'eat':
        await doEat(act.prefer === 'golden_apple')
        break
      case 'tactical_retreat':
      case 'survival_retreat':
        await doRetreatTo(act.target, Boolean(act.use_shield))
        break
      case 'exit_water':
        await doExitWater()
        break
      case 'board_boat':
        await doBoardBoat(act.boat_id)
        break
      case 'place_and_board_boat':
        await doPlaceAndBoardBoat()
        break
      case 'row_boat':
        await doRowBoat(act.target)
        break
      case 'craft':
        await doCraft({ item: act.item, count: act.count || 1, label: act.label || act.item, user: OWNER || '', cancelled: false })
        break
      case 'hold_at_shore':
        bot.pathfinder.setGoal(null)
        bot.clearControlStates()
        break
      case 'extinguish_in_rain':
        bot.pathfinder.setGoal(null)
        break
      case 'extinguish_in_water': {
        if (!allowSwimNow) break
        const w = bot.findBlock({ matching: (b) => isWaterBlock(b), maxDistance: 20 })
        if (w) await goNear(w.position, 1, 5000)
        break
      }
      case 'use_water_bucket_feet': {
        const wb = bot.inventory.items().find((i) => i.name === 'water_bucket')
        if (wb) {
          try {
            await bot.equip(wb, 'hand')
            await bot.lookAt(bot.entity.position.offset(0, -1, 0), true)
            bot.activateItem()
            await sleep(500)
            bot.activateItem()
          } catch { /* ignore */ }
        }
        break
      }
      case 'escape_fire': {
        const safe = findNearestDryShore(8)
        if (safe) await goNear(safe, 1, 4000)
        break
      }
      case 'engage_hostile':
      case 'creeper_kite': {
        const target = bot.entities[act.target_id]
        if (target && !isProtectedTarget(target) && (!act.avoid_water || !isEntityInWater(target))) {
          if (!(await equipTool('sword'))) await equipTool('axe')
          await fight({ cancelled: false }, target, act.type === 'creeper_kite')
        }
        break
      }
      case 'ranged_attack': {
        const target = bot.entities[act.target_id]
        if (target && !isProtectedTarget(target)) await doRangedAttack(target)
        break
      }
      case 'hunt_food': {
        const prey = bot.entities[act.target_id]
        if (prey && !isProtectedTarget(prey) && (!act.avoid_water || !isEntityInWater(prey))) {
          if (!(await equipTool('sword'))) await equipTool('axe')
          await fight({ cancelled: false }, prey, false)
          await pickupDrops({ cancelled: false })
        }
        break
      }
      default:
        break
    }
  }

  if (dec.resume_task && pausedTask && !running) {
    const restored = pausedTask
    pausedTask = null
    submit([restored], restored.user || OWNER || '')
  }
}

bot.once('spawn', () => {
  try {
    movements = new Movements(bot)
    movements.canDig = false              // never dig tunnels or break player structures automatically
    movements.scafoldingBlocks = []       // do not place scaffolding blocks (mineflayer-pathfinder spelling)
    movements.scaffoldingBlocks = []
    movements.allow1by1towers = false
    applyWaterMovementPolicy(hasWaterBreathingNow())
    bot.pathfinder.thinkTimeout = 4000
  } catch (err) {
    console.log('pathfinder:', err.message)
  }
  event('spawn', '', 0)
  if (SKIN) {
    setTimeout(() => {
      try {
        bot.chat('/skin ' + SKIN)
      } catch (err) {
        console.log('[skin]', err.message)
      }
    }, 2500)
  }
  if (bot.entity) {
    try {
      const places = loadPlaces()
      if (!places['спавн']) upsertPlace('спавн', bot.entity.position)
    } catch (err) {
      console.log('[places]', err.message)
    }
  }

  // Listen to explosion and creeper/TNT fuse sound packets (cross-version)
  if (bot._client) {
    bot._client.on('explosion', () => { lastExplosionAt = Date.now() })
    bot._client.on('named_sound_effect', (pkt) => {
      const sname = String(pkt?.soundName || '').toLowerCase()
      if (sname.includes('explode')) lastExplosionAt = Date.now()
      if (sname.includes('creeper.primed') && bot.entity) {
        const nearCr = bot.nearestEntity((e) => e.name === 'creeper' && e.position.distanceTo(bot.entity.position) <= 10)
        if (nearCr) primedCreeperUntil.set(nearCr.id, Date.now() + 2200)
      }
    })
  }

  let wasDay = bot.time?.isDay ?? true
  setInterval(async () => {
    if (!bot.entity) return
    const isDay = bot.time?.isDay ?? true
    if (wasDay && !isDay) event('night', '', 60000)
    wasDay = isDay

    if (!AUTO_AI || aiBusy) return
    aiBusy = true
    try {
      const snap = buildWorldSnapshot()
      const dec = await post('/mc/decide', snap)
      await executePythonDecision(dec)
    } catch (err) {
      console.log('[Python MC AI]', err.message)
    } finally {
      aiBusy = false
    }
  }, 350)
})

bot.on('health', () => {
  if (bot.health > 0 && bot.health <= 6) event('low_health', '', 30000)
})
bot.on('death', () => {
  if (bot.entity?.position) {
    try { upsertPlace('смерть', bot.entity.position) } catch (err) { console.log('[places]', err.message) }
  }
  cancelAll()
  event('death', '', 3000)
})

// ======================= chat =======================
bot.on('chat', async (username, message) => {
  if (username === bot.username) return
  const m = message.match(/^\s*(?:j|дж|джей)(?:[\s,:!]+(.*))?$/i)
  if (!m) return
  const text = (m[1] || '').trim()

  const res = await post('/chat', { user: username, text, game: 'minecraft' })
  const actions = Array.isArray(res.actions) ? res.actions : []
  if (actions.length) {
    if (OWNER && username !== OWNER) return say('Приказы отдаёт владелец.')
    if (res.reply) say(res.reply)
    return submit(actions, username)
  }
  if (res.reply) say(res.reply)
})

bot.on('kicked', (reason) => console.log('Kicked:', reason))
bot.on('error', (err) => console.log('Error:', err.message))
bot.on('end', () => {
  console.log('Connection closed.')
  process.exit(1)
})
