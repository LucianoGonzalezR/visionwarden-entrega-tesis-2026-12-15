import test from 'node:test';
import assert from 'node:assert/strict';
import {publicMailSender,senderChanges} from '../src/data/mailSender.js';
test('sender response whitelist excludes credentials and vault references',()=>{
  const data=publicMailSender({mode:'SMTP',host:'smtp.example.org',port:587,username:'sender',sender_email:'sender@example.org',password_configured:true,configured:true,password:'secret',credential_ref:'ref'});
  assert.equal(data.senderEmail,'sender@example.org');assert.equal(data.passwordConfigured,true);
  assert.equal('password' in data,false);assert.equal('credential_ref' in data,false);
});
test('empty secret conserves saved password and uses separate sender address',()=>{
  const data={host:' smtp.example.org ',port:'587',username:' sender ',senderEmail:' sender@example.org '};
  assert.deepEqual(senderChanges(data,''),{host:'smtp.example.org',port:587,username:'sender',sender_email:'sender@example.org'});
  assert.equal(senderChanges(data,'new-secret').password,'new-secret');
});
