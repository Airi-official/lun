# คู่มือเรียนภาษา Lun

คู่มือนี้พาเริ่มจากสคริปต์แรกไปจนถึงการจัดโครงสร้างโปรเจกต์จริง โดยใช้ CLI
และตัวอย่างที่ทำงานแบบ offline ได้ Lun ใช้ไฟล์นามสกุล `.lun` และไม่จำเป็นต้อง
ติดตั้ง dependency เพิ่มสำหรับการใช้งานพื้นฐาน

## เตรียมเครื่องมือ

ต้องใช้ Python 3.10 ขึ้นไป ติดตั้ง Lun จาก source ในระหว่างที่ยังไม่มีการเผยแพร่
แพ็กเกจบน PyPI:

```bash
python -m pip install "lun @ git+https://github.com/Airi-official/lun.git"
lun --version
```

สร้างไฟล์เริ่มต้น ตรวจโค้ด และรัน:

```bash
lun init hello.lun --template script
lun check hello.lun
lun run hello.lun
```

## ระดับเริ่มต้น: ตัวแปร ฟังก์ชัน และเงื่อนไข

```lun
const greeting = "สวัสดี"
let name = "Lun"

fn greet(person) {
    return `${greeting} ${person}!`
}

if (name != "") {
    print(greet(name))
}
```

ใช้ `let` กับค่าที่เปลี่ยนได้ และ `const` กับค่าที่ไม่ควรถูกกำหนดใหม่
ข้อมูลพื้นฐานที่ใช้บ่อยได้แก่ ตัวเลข ข้อความ `true`/`false`, `null`, list
และ dictionary:

```lun
let scores = [8, 10, 9]
let student = { name: "Mali", active: true }
print(student.name)
print(scores[0])
```

ลองแก้โค้ดแล้วตรวจข้อผิดพลาดโดยไม่ต้องรัน:

```bash
lun check hello.lun
lun check hello.lun --watch
```

กด `Ctrl+C` เพื่อหยุด watch mode; โหมดนี้ตรวจ syntax, import และ static
diagnostics แต่ไม่ execute โปรแกรม ใช้ `lun run hello.lun --watch` เมื่อต้องการ
ให้โปรแกรมรันใหม่เมื่อไฟล์เปลี่ยน

## ระดับกลาง: list, error handling และการแยกไฟล์

วนอ่าน list ด้วย `for` และจัดการข้อผิดพลาดด้วย `try`/`catch`:

```lun
let names = ["Mali", "Niran"]
for name in names {
    print(`ยินดีต้อนรับ ${name}`)
}

try {
    let value = int("42")
    print(value)
} catch (err) {
    print(`แปลงค่าไม่สำเร็จ: ${err}`)
}
```

แยกฟังก์ชันไว้ในไฟล์ เช่น `greetings.lun` แล้วนำเข้า:

```lun
// greetings.lun
fn greet(name) {
    return `สวัสดี ${name}`
}
```

```lun
// main.lun
use "./greetings.lun" as greetings
print(greetings.greet("Mali"))
```

ตรวจไฟล์หลักเพื่อให้ Lun ตรวจ local imports ต่อเนื่องด้วย:

```bash
lun check main.lun --strict
```

`--strict` ทำให้ warning เป็นข้อผิดพลาด ใช้ก่อนส่งงานหรือรวมโค้ด

## ระดับสูง: async, โมดูล และการทดสอบ

การเรียก async ของ standard library จะถูกจัดการโดย runtime โดยไม่ต้องเขียน
`await` ใน `.lun` ตัวอย่างเช่น `sleep(1)` หรือการเรียกบริการ HTTP; เริ่มจาก
ตัวอย่างใน `examples/` และคู่มือ API ใน README ก่อนใช้กับบริการจริง

ทำงานเป็นวงจรเล็ก ๆ:

1. เขียนฟีเจอร์พร้อมจัดฟังก์ชันและ local modules ให้ชัดเจน
2. ใช้ `lun check main.lun --strict --watch` ตรวจระหว่างแก้
3. เพิ่ม regression test ใน `tests/` สำหรับพฤติกรรมที่เพิ่มหรือแก้
4. รัน `python -m pytest` และ `ruff check src tests`
5. ตรวจการเปลี่ยนแปลงด้วย `git diff` ก่อนส่งงาน

สร้าง Python หรือ AST สำหรับตรวจสอบและเชื่อมกับเครื่องมืออื่น:

```bash
lun build main.lun --to python -o main.py
lun build main.lun --to ast --stats -o main.ast.json
```

ใช้ `use <plugin>` เฉพาะแพ็กเกจที่เชื่อถือได้: plugin เป็น Python code ที่รัน
ใน process เดียวกับ Lun ไม่ใช่ sandbox และการติดตั้งอัตโนมัติสามารถปิดได้ด้วย
`LUN_NO_AUTO_INSTALL=1` อย่าใส่ token ใน source; โหลดค่าลับจาก environment เช่น
`env("SERVICE_TOKEN")` และอย่า commit ไฟล์ `.env`.

## อ่านต่อ

- [README และคู่มือ API](../README.md)
- [ตัวอย่างที่รันได้](../examples/)
- [แผนพัฒนา](roadmap.md)
- [ประวัติการอัปเดต](Update.md)
