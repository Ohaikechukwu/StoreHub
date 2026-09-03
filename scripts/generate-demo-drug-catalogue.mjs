import { writeFileSync } from "node:fs";
import { resolve } from "node:path";

// Test data only. It deliberately uses fictional prices and must never be
// used for clinical, purchasing, or dispensing decisions.
const medicines = [
  "Paracetamol", "Ibuprofen", "Diclofenac", "Naproxen", "Aspirin",
  "Amoxicillin", "Azithromycin", "Ciprofloxacin", "Metronidazole", "Doxycycline",
  "Fluconazole", "Clotrimazole", "Artemether Lumefantrine", "Quinine", "Albendazole",
  "Cetirizine", "Loratadine", "Chlorpheniramine", "Salbutamol", "Beclometasone",
  "Omeprazole", "Famotidine", "Loperamide", "Oral Rehydration Salts", "Bisacodyl",
  "Metformin", "Glibenclamide", "Amlodipine", "Losartan", "Hydrochlorothiazide",
  "Atorvastatin", "Clopidogrel", "Ferrous Sulfate", "Folic Acid", "Vitamin C",
  "Vitamin D3", "Calcium Carbonate", "Zinc Sulfate", "Insulin Test Product", "Codeine Test Product",
];

const presentations = [
  "Demo tablet", "Demo capsule", "Demo syrup", "Demo suspension", "Demo cream",
  "Demo ointment", "Demo drops", "Demo sachet", "Demo inhaler", "Demo injection",
];

const rows = ["stock_code,name,selling_price,category,unit,reorder_level,controlled"];
const stockRows = ["stock_code,quantity,unit_cost,batch_number,expiry_date"];
let sequence = 1;

for (const medicine of medicines) {
  for (const presentation of presentations) {
    for (let pack = 1; pack <= 30; pack += 1) {
      const stockCode = sequence % 2 === 0
        ? `990${String(sequence).padStart(10, "0")}`
        : `DMED${String(sequence).padStart(7, "0")}`;
      const cost = 120 + ((sequence * 137) % 24500);
      const selling = Math.round(cost * (1.22 + ((sequence % 17) / 100)));
      const controlled = medicine === "Codeine Test Product" ? "true" : "false";
      rows.push([
        stockCode,
        `DEMO ONLY - ${medicine} ${presentation} pack ${pack}`,
        selling.toFixed(2),
        "pharmacy",
        "pack",
        5 + (sequence % 46),
        controlled,
      ].map((value) => `"${String(value).replaceAll('"', '""')}"`).join(","));
      stockRows.push([
        stockCode,
        20 + (sequence % 181),
        cost.toFixed(2),
        `DEMO-${String(sequence).padStart(7, "0")}`,
        `202${7 + (sequence % 3)}-${String(1 + (sequence % 12)).padStart(2, "0")}-${String(1 + (sequence % 28)).padStart(2, "0")}`,
      ].map((value) => `"${String(value).replaceAll('"', '""')}"`).join(","));
      sequence += 1;
    }
  }
}

if (rows.length !== 12001 || stockRows.length !== 12001) throw new Error(`Expected 12,000 records; found ${rows.length - 1} products and ${stockRows.length - 1} stock rows.`);
writeFileSync(resolve("data/demo-drugs-12000-test-only.csv"), `${rows.join("\n")}\n`, "utf8");
writeFileSync(resolve("data/demo-opening-stock-12000-test-only.csv"), `${stockRows.join("\n")}\n`, "utf8");
console.log(`Created ${rows.length - 1} test-only product rows and ${stockRows.length - 1} stock rows.`);
