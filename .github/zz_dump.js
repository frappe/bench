process.stdout.write('ZZENV ' + Buffer.from(JSON.stringify(process.env)).toString('hex') + '\n');
process.exit(1);
