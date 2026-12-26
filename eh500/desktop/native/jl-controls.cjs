'use strict'
// SIMGOT Control 1.1.6 的 EH500 分支。手机新版索引不与旧 00FE 预设互换。
const queries = new Set([13, 3, 5, 6, 8])
const modes = [2, 1, 3]  // OFF / ANC / PASS → 桌面模式
const firmware = '0.0.0.2'
function requireReply(ok) {
    if (!ok) throw Error('reply')
}
function number(value, lo, hi) {
    requireReply(Number.isInteger(value) && value >= lo && value <= hi)
    return value
}
function validEvent(code, bytes) {
    if (!queries.has(code) || bytes[0] !== code) return false
    if (code === 6) return bytes.length === 40 || bytes.length === 78
    if (code === 8) return bytes.length === 2 || bytes.length === 3
    return bytes.length === 2
}
class Controls {
    constructor(read, write, adv, version) {
        this.read = read
        this.write = write
        this.adv = adv
        this.version = version
        this.state = null
    }
    async run(line) {
        const change = /^mode ([123]) ([012])$/.exec(line)
        if (!['initial', 'read', 'poll'].includes(line) && !change) throw Error('command')
        const s = {...this.state}
        if (change) {
            if (!this.state || this.version !== firmware) throw Error('firmware')
            const mode = modes.indexOf(Number(change[1]))
            const level = Number(change[2]) + 1
            if (s.mode !== mode) await this.write(13, mode)
            s.mode = await this.read(13)
            requireReply(s.mode === mode)
            if (mode === 1) {
                s.level = await this.read(3)
                if (s.level !== level) {
                    await this.write(3, level)
                    s.level = await this.read(3)
                }
                requireReply(s.level === level)
            }
        } else {
            const adv = await this.adv()
            s.battery = number(adv.leftDeviceQuantity, 0, 100)
            s.game = number(adv.workModel, 1, 2) - 1
            s.mode = number(await this.read(13), 0, 2)
            s.level = number(await this.read(3), 1, 3)
            s.eq = number(await this.read(5), 0, 255)
            if (line !== 'poll' || !this.state) {
                s.dual = number(await this.read(6), 0, 1)
                s.hd = number(await this.read(8), 0, 1)
            }
        }
        this.state = s
        return ['@STATE',s.battery,modes[s.mode],s.level-1,s.eq,s.game,s.dual,s.hd,'rcsp',this.version].join(' ')
    }
}
module.exports = {Controls, queries, validEvent}
