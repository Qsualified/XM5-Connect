// 仅使用杰理 SDK 的公开连接和 RCSP 接口。标准输入输出仅连接本机蓝牙桥。
'use strict'
const readline=require('node:readline')
const jl=require('../../vendor/jl-rcsp/jl_rcsp_2.2.0_ota.js')
const say=s=>process.stdout.write(s+'\n')
jl.RcspLog.setLogOption({output(){}})
for(const name of ['log','debug','warn','info','error'])console[name]=()=>{}
const device=new jl.BtDevice('EH500','SIMGOT EH500')
const sdk=new jl.RcspImpl()
const cb=new jl.OnRcspCallback()
const auth=new jl.Auth()
let verified=false, ready=false, stopped=false, job=false
const inspect=process.argv.includes('--inspect')

function finish(error) {
    if(stopped)return
    stopped=true
    if(error)say('@ERROR '+error)
    process.exitCode=error?1:0
    lines.close()
    try { auth.stopAuth();sdk.destroy() } catch{}
    setImmediate(()=>process.exit(process.exitCode))
}
function note(msg){if(inspect)say('INFO '+msg)}
function send(bytes){
    if(stopped)return false
    const data=Buffer.from(bytes)
    if(!data.length || data.length>1024){finish('packet');return false}
    say('!'+data.toString('base64'))
    return true
}
const {Controls,queries,validEvent}=require('./jl-controls.cjs')
let pending=null, allowWrite=null, controls=null
function permitted(data){
    if(data.length<9 || data[0]!=254 || data[1]!=220 || data[2]!=186 || data.at(-1)!=239 ||
       data.length!==8+data.readUInt16BE(5))return false
    const op=data[4]
    if(!(data[3]&128))return op===255 || op===194 || op===209
    if(op===3 || op===193)return data.length===14 || data.length===13
    if(op===209)return data.length===11
    if(op!==255 || data.length!==11)return false
    if(queries.has(data[8]) && data[9]===255)return true
    // 只接受刚才由用户发起的一次模式/力度设置，禁止 SDK 自动重播。
    if(inspect || !allowWrite || data[8]!==allowWrite[0] || data[9]!==allowWrite[1])return false
    allowWrite=null
    return true
}
sdk.setOnSendDataCallback({sendDataToDevice(_,bytes){
    const data=Buffer.from(bytes)
    if(!verified || !permitted(data)){
        note('blocked opcode='+data[4]+' size='+data.length)
        finish('command')
        return false
    }
    return send(data)
}})
function command(cmd){
    return new Promise((resolve,reject)=>{
        const t=Date.now()
        sdk.sendRCSPCommand(device,cmd,2100,{
            onCmdResponse(_,answer){
                const status=answer.getStatus()
                const op=answer.getOpCode()
                if(op!==cmd.getOpCode() || answer.getSn()!==cmd.getSn() || status!==0){
                    note('response opcode='+op+' status='+status)
                    return reject(Error('reply'))
                }
                say('RX seq='+answer.getSn()+' ms='+(Date.now()-t))
                resolve(answer.getResponse())
            },
            onError(_,code){note('read failure '+cmd.getOpCode()+' '+code);reject(Error('timeout'))}
        })
    })
}
const delay=ms=>new Promise(r=>setTimeout(r,ms))
function custom(bytes){
    const param=new jl.CommandParam()
    param.setPayload(Uint8Array.from(bytes))
    return command(new jl.CmdCustom(param))
}
async function read(code){
    // FF 的成功应答只确认接收，实际值由另一条 FF 事件提供。两者均到达才确认。
    let timer
    const event=new Promise((resolve,reject)=>{
        pending={code,resolve,reject}
        timer=setTimeout(()=>reject(Error('timeout')),2600)
    })
    try {
        const [,value]=await Promise.all([custom([code,255]),event])
        return value
    } finally {clearTimeout(timer);pending=null}
}
async function write(code,value){
    if(inspect || !(code===13 && value>=0 && value<=2 || code===3 && value>=1 && value<=3))
        throw Error('command')
    allowWrite=[code,value]
    try {await custom(allowWrite);await delay(180)}
    finally {allowWrite=null}
}
async function run(line){
    if(job)return finish('busy')
    job=true
    try {
        if(!controls){
            const info=sdk.getDeviceInfo(device)
            const raw=String(info?.versionName||'').trim()
            note('SDK version='+raw.replace(/[^0-9vV._: -]/g,'?').slice(0,18))
            const version=raw.replace(/^[vV][_: -]?\s*/,'')
            if(!/^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(version))throw Error('firmware')
            controls=new Controls(read,write,()=>command(new jl.CmdGetADVInfo(new jl.ParamGetADVInfo(0x21))),version)
            await delay(150)
        }
        say(await controls.run(line))
        if(inspect)finish()
    } catch(error){
        const msg=error.message
        finish(['timeout','reply','firmware','command'].includes(msg)?msg:'sdk')
    } finally {job=false}
}
cb.onRcspInit=(_,ok)=>{
    if(!ok)return finish('init')
    if(ready)return
    ready=true
    clearTimeout(timer)
    run('initial')
}
cb.onRcspCommand=(_,cmd)=>{
    const op=cmd.getOpCode()
    if(op===255){
        const data=Buffer.from(cmd.getParam().getPayload())
        if(pending && pending.code===data[0]){
            if(validEvent(pending.code,data))pending.resolve(data[1])
            else pending.reject(Error('reply'))
        }
    }
    if(op===255 && cmd.isNeedResponse()){
        const answer=new jl.CmdRespParam()
        answer.setStatus(0)
        answer.setSn(cmd.getSn())
        answer.setPayload(new Uint8Array())
        cmd.setResponse(answer)
        cmd.setCommand(false)
        cmd.setNeedResponse(false)
        sdk.sendRCSPCommand(device,cmd,1500,null)
    }
}
cb.onRcspError=(_,code)=>note('sdk status='+code)
cb.onMandatoryUpgrade=()=>finish('firmware')
sdk.addOnRcspCallback(cb)
const lines=readline.createInterface({input:process.stdin,crlfDelay:Infinity})
lines.on('line',line=>{
    if(line==='close')return finish()
    if(line.startsWith('!')){
        const data=new Uint8Array(Buffer.from(line.slice(1),'base64'))
        if(verified)sdk.transmitDeviceData(device,data)
        else auth.handlerAuth(device.deviceId,data)
    } else if(ready)run(line)
})
lines.on('close',()=>finish())
process.on('uncaughtException',()=>finish('sdk'))
const timer=setTimeout(()=>finish(verified?'init':'timeout'),9500)
auth.startAuth(device.deviceId,{
    onSendData:(_,bytes)=>send(new Uint8Array(bytes)),
    onAuthFailed:()=>finish('auth'),
    onAuthSuccess:()=>{
        if(verified)return
        verified=true
        note('auth ok')
        sdk.transmitDeviceState(device,jl.ConnectState.CONNECTED)
    }
})
