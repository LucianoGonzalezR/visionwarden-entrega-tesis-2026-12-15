import test from 'node:test';
import assert from 'node:assert/strict';
import {validNotificationEmail} from '../src/data/detectionSettings.js';
test('email validation accepts common addresses and empty input to disable notifications',()=>{
  for(const email of ['', '  ', 'name@example.com', 'name+alerts@example.com', 'first.last@sub.example.com.ar', ' name@example.com '])assert.equal(validNotificationEmail(email),true,email);
});
test('email validation rejects missing @, incomplete domains and malformed addresses',()=>{
  for(const email of ['nameexample.com','name@','@example.com','name@example','name@@example.com','name @example.com','name@ex ample.com','name@-example.com','name@example..com','.name@example.com','name..other@example.com','name<other@example.com'])assert.equal(validNotificationEmail(email),false,email);
});
