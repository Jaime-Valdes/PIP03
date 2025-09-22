# Examples: User Stories for AI-Enhanced Running Shoe ETL

This file shows two realistic workflows using your project:

1. **Without data enrichment** – the raw scrape only  
2. **With data enrichment** – scrape + GTIN + AI “use case”

Each story highlights how hard it is to pick the *right* shoe from specs alone—and how the AI label makes that decision faster and clearer.

---

## User Story 1 — Raw Scrape Only (No Enrichment)

### Persona
**Maya**, a new runner, wants a comfortable, high-cushion shoe for easy mileage. She’s heard HOKA is good but doesn’t know which model fits “easy/recovery” days.

### Problem
Specs are overwhelming. She sees:
- **Weight** in ounces/grams  
- **Drop** in mm  
- Mentions of **plate** (or none)  
- A **price** and a link  

But nothing that says, “This one is ideal for easy/recovery runs.”

### What Maya runs
```bash
# Scrape brand pages and save ONLY the raw dataset (skip APIs)
python main.py --brand "HOKA" --no-upc --no-ai --max 20 --pages 6 --debug
What the project produces

runrepeat_hoka_raw.csv – the scraped table (brand, model, price, weight, drop, plate, url)

Example snippet (CSV excerpt):

brand,model,price,weight,drop,plate,url
HOKA,Clifton 9,$145,8.8 oz (249g),6.0 mm,none,https://runrepeat.com/hoka-clifton-9
HOKA,Bondi 9,$170,10.7 oz (303g),4.0 mm,none,https://runrepeat.com/hoka-bondi-9
HOKA,Rocket X 2,$250,7.1 oz (201g),5.0 mm,Carbon plate,https://runrepeat.com/hoka-rocket-x-2
```
Why this is still hard

“Clifton vs Bondi vs Rocket X 2” looks like a blur of numbers if you’re new.

Which one is best for recovery days? Specs hint at intent (e.g., carbon plate suggests racing), but it’s not explicit.

If she filters by weight or drop, she still might pick a racer for easy days by mistake.

Outcome: Maya has good data, but needs extra reasoning to map specs → use case.

User Story 2 — Full Enrichment (GTIN + AI “Use Case”)
Persona

Logan, a triathlete, needs two types of shoes:

A “race day” shoe for half-marathon pace

A “recovery run” shoe for easy days

He doesn’t want to read dozens of reviews.

What Logan runs
```bash
# Full pipeline: scrape + GTIN via UPCitemdb + AI "use case" via DeepSeek
python main.py --brand "HOKA" --max 20 --pages 6 --debug
```

Ensure your environment has DEEPSEEK_API_KEY set (or a .env file with it).
The program also writes the raw dataset automatically, so Logan gets both files.

What the project produces
```bash
runrepeat_hoka_raw.csv – raw scrape (baseline)

runrepeat_hoka.csv – enriched with:

gtin (when available; "n/a" otherwise)

use case – AI label: recovery run | long run | tempo run | track workout | race day

Example snippet (CSV excerpt):

brand,model,price,weight,drop,plate,gtin,use case,url
HOKA,Clifton 9,$145,8.8 oz (249g),6.0 mm,none,8809705712345,recovery run,https://runrepeat.com/hoka-clifton-9
HOKA,Bondi 9,$170,10.7 oz (303g),4.0 mm,none,n/a,long run,https://runrepeat.com/hoka-bondi-9
HOKA,Rocket X 2,$250,7.1 oz (201g),5.0 mm,Carbon plate,n/a,race day,https://runrepeat.com/hoka-rocket-x-2
```
Why this solves the problem
The “use case” column collapses complex specs into a single, actionable label:

Rocket X 2 → race day

Clifton 9 → recovery run

Bondi 9 → long run

Logan can instantly segment shoes by purpose—no guesswork:

Filter race day for competition

Filter recovery run for easy mileage

Filter tempo run for threshold workouts

The GTIN helps downstream tasks: joining with retailer catalogs, price trackers, or inventory systems.

Outcome for Logan:
Picks Rocket X 2 for races (light, plated), and Clifton 9 for recovery/easy. No need to parse every spec or read dozens of subjective reviews—the dataset is decision-ready.

Takeaways
Without enrichment: You get clean, structured specs—but you still need domain knowledge to map specs → use cases.

With enrichment: The AI adds a trustworthy, standardized “use case” label, making the dataset instantly filterable and practical for real training needs.