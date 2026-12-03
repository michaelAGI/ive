import assert from 'node:assert/strict'
import {test} from 'node:test'
import {groupNotifications,affectedSessions,notificationDuration,needsAttention,unseenAttentionCount,bellNotifications} from '../src/lib/notificationPresentation.js'
test('group identical hook recovery across sessions, keep every action separate',()=>{
 const notices=[{id:'1',reason:'codex_hooks_untrusted',sessionId:'a',timestamp:1},{id:'2',reason:'codex_hooks_untrusted',session_id:'b',timestamp:2},{id:'3',reason:'codex_hooks_untrusted',sessionId:'a',timestamp:3},{id:'u',action:{onClick:()=>{}},timestamp:4},{id:'v',action:{onClick:()=>{}},timestamp:5}]
 const groups=groupNotifications(notices)
 assert.equal(groups.length,3);assert.equal(groups[0].key,'v')
 assert.equal(groups[2].notices.length,3)
 assert.deepEqual(affectedSessions(groups[2].notices,{a:{id:'a'},b:{id:'b'}}),[{id:'a'},{id:'b'}])
})
test('every notice leaves the screen; recovery and action notices keep the bell badge',()=>{
 for(const type of ['warning','error','auth_failed','permission','plan_ready']){assert.equal(notificationDuration({type}),12000);assert.equal(needsAttention({type}),true)}
 assert.equal(needsAttention({type:'success',action:{}}),true)
 assert.equal(needsAttention({reason:'codex_hooks_untrusted'}),true)
 assert.equal(notificationDuration({type:'success'}),5000)
 assert.equal(notificationDuration({type:'info'}),8000)
 assert.equal(notificationDuration({type:'session_done'}),8000)
 assert.equal(needsAttention({type:'session_done'}),false)
})
test('bell lists everything except inline quick actions; badge counts unseen attention notices',()=>{
 const list=[{id:1,type:'warning',shelved:true},{id:2,type:'success',shelved:true},{id:3,type:'error',shelved:true,seen:true},{id:4,type:'error'},{id:5,type:'skill_suggestion',shelved:true}]
 assert.deepEqual(bellNotifications(list,new Set(['skill_suggestion'])).map(n=>n.id),[1,2,3,4])
 assert.equal(unseenAttentionCount(list),1)
})
