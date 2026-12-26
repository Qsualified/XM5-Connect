'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const {Controls,validEvent} = require('../native/jl-controls.cjs')

function simulated(version='0.0.0.2', ignore=false) {
    const values = {13:1,3:3,5:254,6:0,8:1}
    const log = []
    const ctl = new Controls(async code => values[code], async (code, value) => {
        log.push([code,value])
        if (!ignore) values[code] = value
    }, async () => ({leftDeviceQuantity:40,workModel:1}),version)
    return {ctl,log}
}
test('initial and poll preserve the observed FE value and do not write', async ()=>{
    const {ctl,log}=simulated()
    for (const cmd of ['initial','poll','read'])
        assert.equal(await ctl.run(cmd),'@STATE 40 1 2 254 0 0 1 rcsp 0.0.0.2')
    await assert.rejects(ctl.run('eq 3'),/command/)
    await assert.rejects(ctl.run('mode 1 3'),/command/)
    assert.deepEqual(log,[])
})
test('user choices match the official mode and depth values',async ()=>{
    const {ctl,log}=simulated()
    await ctl.run('initial')
    for (const [mode,level] of [[1,2],[3,2],[2,2],[1,0],[1,1],[1,2]]) {
        const line=await ctl.run('mode '+mode+' '+level)
        assert.equal(line,'@STATE 40 '+mode+' '+level+' 254 0 0 1 rcsp 0.0.0.2')
    }
    assert.deepEqual(log,[[13,2],[13,0],[13,1],[3,1],[3,2],[3,3]])
})
test('missing change is rejected after readback without retry', async ()=>{
    const {ctl,log}=simulated('0.0.0.2',true)
    await ctl.run('initial')
    await assert.rejects(ctl.run('mode 2 0'),/reply/)
    assert.deepEqual(log,[[13,0]])
})
test('unknown firmware is read-only and malformed status cannot replace a snapshot',async ()=>{
    const {ctl,log}=simulated('0.0.0.3')
    await ctl.run('initial')
    await assert.rejects(ctl.run('mode 1 0'),/firmware/)
    assert.deepEqual(log,[])
    ctl.read=async ()=>255
    await assert.rejects(ctl.run('poll'),/reply/)
    assert.equal(ctl.state.level,3)
    assert.ok(!validEvent(6,[6,0]))
    assert.ok(!validEvent(13,[3,1]))
    assert.ok(validEvent(3,[3,1]))
    assert.ok(validEvent(6,[6,...new Array(39).fill(0)]))
})
