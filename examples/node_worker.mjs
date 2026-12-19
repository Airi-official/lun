import { stdin, stdout } from "node:process";

let input = "";
for await (const chunk of stdin) input += chunk;

const request = input ? JSON.parse(input) : {};
stdout.write(JSON.stringify({
  message: `Hello, ${request.name ?? "World"} from Node.js!`,
}));
