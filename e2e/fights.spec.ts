import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { test as base, expect, type APIRequestContext, type Page } from '@playwright/test';

const SESSIONS = 'http://localhost:8000/api/combat/sessions/';

type Action = { attack_name: string; description: string; hit: boolean | null; damage_amount: number | null };

/** One hero against one monster, on the real website and the real backend. */
class Fight {
  constructor(private page: Page, private api: APIRequestContext, private id: number, readonly hero: number) {}

  async session() {
    const response = await this.api.get(`${SESSIONS}${this.id}/`);
    expect(response.ok()).toBeTruthy();
    return response.json();
  }

  async heroState() {
    return (await this.session()).participants.find((p: { id: number }) => p.id === this.hero);
  }

  async heroConditions(): Promise<string[]> {
    const hero = (await this.session()).participants.find((p: { id: number }) => p.id === this.hero);
    return hero.conditions.map((c: { name: string } | string) => (typeof c === 'string' ? c : c.name).toLowerCase());
  }

  /** Everything that happened so far. The hero only ends their turns, so it's all the monster's doing. */
  async actions(): Promise<Action[]> {
    return (await this.session()).actions;
  }

  /** Press End Turn on the page and wait until the monster has moved and it's the hero's turn again. */
  async endTurn() {
    const round = (await this.session()).current_round;
    await this.page.getByRole('button', { name: /End Turn/ }).first().click();
    await expect.poll(async () => {
      const session = await this.session();
      return session.current_round > round && session.current_participant?.id === this.hero;
    }, { timeout: 20_000 }).toBeTruthy();
  }

  /** Some battlefields start with a pillar between the two, which blocks spells. */
  async letMonsterComeClose() {
    await this.endTurnsUntil(async () => {
      const { participants } = await this.session();
      const hero = participants.find((p: { id: number }) => p.id === this.hero);
      const monster = participants.find((p: { id: number }) => p.id !== this.hero);
      return Math.abs(hero.position_x - monster.position_x) <= 5 && Math.abs(hero.position_y - monster.position_y) <= 5;
    });
  }

  /** End turns until something has happened. The dice are real, so it may take a few. */
  async endTurnsUntil(happened: () => Promise<boolean>, turns = 10) {
    for (let turn = 0; turn < turns; turn++) {
      await this.endTurn();
      if (await happened()) return;
    }
    const log = (await this.actions()).map((a) => a.description).join('\n');
    throw new Error(`It didn't happen in ${turns} turns. The monster did:\n${log}`);
  }
}

const data = () => JSON.parse(readFileSync(join(__dirname, '.data.json'), 'utf8'));
let nextHero = 0;

const test = base.extend<{ startFight: (monster: string, hero?: number) => Promise<Fight>; problems: string[] }>({
  // Fail a test when the page breaks or the backend refuses something
  problems: [async ({ page }, use) => {
    const problems: string[] = [];
    page.on('pageerror', (error) => problems.push(`Page error: ${error.message}`));
    page.on('response', (response) => {
      if (response.status() >= 400 && response.url().includes(':8000')) {
        problems.push(`${response.status()} from ${response.request().method()} ${response.url()}`);
      }
    });
    await use(problems);
    expect(problems).toEqual([]);
  }, { auto: true }],

  startFight: async ({ page, playwright }, use, testInfo) => {
    const { token, heroes, monsters } = data();
    const api = await playwright.request.newContext({ extraHTTPHeaders: { Authorization: `Bearer ${token}` } });
    await use(async (monster, chosen) => {
      const hero = chosen ?? heroes[(testInfo.parallelIndex * 4 + nextHero++) % heroes.length];
      const created = await api.post(`${SESSIONS}practice_mode/`, {
        data: { name: testInfo.title, character_ids: [hero], enemies: [{ enemy_id: monsters[monster], name: monster }] },
      });
      expect(created.status()).toBe(201);
      const { session, characters_added, enemies_added } = await created.json();
      const heroId = characters_added[0].participant_id;
      await api.post(`${SESSIONS}${session.id}/roll_initiative/`, {
        data: { overrides: { [heroId]: 30, [enemies_added[0].participant_id]: 1 } },
      });
      expect((await api.post(`${SESSIONS}${session.id}/start/`)).ok()).toBeTruthy();

      await page.addInitScript((value) => localStorage.setItem('token', value), token);
      await page.goto(`/combat/${session.id}`);
      await expect(page.getByRole('button', { name: /End Turn/ }).first()).toBeEnabled();
      return new Fight(page, api, session.id, heroId);
    });
    await api.dispose();
  },
});

test('log in and find a monster with its SRD 5.2 hit points', async ({ page }) => {
  await page.goto('/login');
  await page.getByPlaceholder('LordNeverember').fill('tester');
  await page.getByPlaceholder('••••••••••••').fill('browser-fights-only');
  await page.locator('button[type=submit]').click();
  await page.waitForFunction(() => !!localStorage.getItem('token'));
  await page.goto('/bestiary');
  await page.getByPlaceholder(/Search monsters/).fill('Zombie');
  await page.getByRole('heading', { name: 'Zombie', exact: true })
    .locator('xpath=following::button[contains(., "Inspect")][1]').click();
  await expect(page.getByText(/Hit Points:/).locator('..')).toContainText('15');
});

test('a login lasts longer than its 15-minute token', async ({ page, problems }) => {
  // Websites from before this fix have no address for renewing logins
  if ((await page.request.post('/backend-auth/token/refresh')).status() === 404) return;
  await page.goto('/login');
  await page.getByPlaceholder('LordNeverember').fill('tester');
  await page.getByPlaceholder('••••••••••••').fill('browser-fights-only');
  await page.locator('button[type=submit]').click();
  await page.waitForFunction(() => !!localStorage.getItem('token'));
  // Twice, because each renewal also replaces the cookie that the next one needs
  for (let renewal = 0; renewal < 2; renewal++) {
    await page.evaluate(() => localStorage.setItem('token', 'expired'));
    await page.goto('/characters');
    await page.waitForFunction(() => (localStorage.getItem('token') ?? '').split('.').length === 3);
    await expect(page.getByText('Tough Tilda 1').first()).toBeVisible();
    await expect(page).toHaveURL(/characters$/);
  }
  // The expired token was refused before each renewal; anything else is a real problem
  expect(problems.filter((problem) => !problem.startsWith('401'))).toEqual([]);
  problems.length = 0;
});

test('a new character is only offered SRD 5.2 species and backgrounds', async ({ page }) => {
  await page.addInitScript((value) => localStorage.setItem('token', value), data().token);
  await page.goto('/characters/create');
  // Waits for the choices, which the page loads after it opens
  const expectChoices = async (label: RegExp, names: string[]) => {
    await page.getByRole('combobox').filter({ hasText: label }).click();
    await expect(page.getByRole('option')).toHaveText(names);
    await page.keyboard.press('Escape');
  };
  await expectChoices(/Select a species/i, ['Orc (2024)']);
  await expectChoices(/Select a background/i, ['None', 'Sage']);
});

test("a Brown Bear's claw knocks the hero prone, and the page shows it", async ({ page, startFight }) => {
  const fight = await startFight('Brown Bear');
  await fight.endTurnsUntil(async () => (await fight.heroConditions()).includes('prone'));
  await expect(page.getByText('Prone', { exact: true }).first()).toBeVisible();
});

test("a Crocodile's bite grapples and restrains", async ({ startFight }) => {
  const fight = await startFight('Crocodile');
  await fight.endTurnsUntil(async () => (await fight.heroConditions()).includes('grappled'));
  expect(await fight.heroConditions()).toEqual(expect.arrayContaining(['grappled', 'restrained']));
});

test("a Giant Spider's web restrains, and its bite deals two types of damage", async ({ startFight }) => {
  const fight = await startFight('Giant Spider');
  let webbed = false;
  await fight.endTurnsUntil(async () => {
    webbed ||= (await fight.heroConditions()).includes('restrained');
    return webbed && (await fight.actions()).some((a) => /piercing and poison damage/.test(a.description));
  }, 25); // the web can miss, and then only recharges on a 5 or 6: in 10 turns, 1 in 100 fights went without
});

test('an Adult Red Dragon breathes fire and casts spells, Fireball only once', async ({ startFight }) => {
  const fight = await startFight('Adult Red Dragon');
  for (let turn = 0; turn < 8; turn++) await fight.endTurn();
  const used = async () => (await fight.actions()).map((a) => a.attack_name);
  const hasCast = (names: string[]) => names.some((name) => ['Fireball', 'Scorching Ray', 'Command'].includes(name));
  const isDone = async () => (await used()).includes('Fire Breath') && hasCast(await used());
  // In 1 of 100 fights, it takes more than those 8 turns to cast its first spell
  if (!(await isDone())) await fight.endTurnsUntil(isDone, 20);
  const names = await used();
  // It chooses between its spells, but has one Fireball a day
  expect(names.filter((name) => name === 'Fireball').length).toBeLessThanOrEqual(1);
});

test('a Mage casts from its own spells and keeps to their daily uses', async ({ page, startFight }) => {
  const fight = await startFight('Mage');
  const cast = async (name: string) => (await fight.actions()).filter((a) => a.attack_name === name).length;
  await fight.endTurnsUntil(async () => (await cast('Fireball')) + (await cast('Cone of Cold')) > 0);
  await expect(page.getByText(/Mage casts/).first()).toBeAttached();
  for (let turn = 0; turn < 5; turn++) await fight.endTurn();
  expect(await cast('Fireball')).toBeLessThanOrEqual(2);
  expect(await cast('Cone of Cold')).toBeLessThanOrEqual(1);
  expect(await cast('Misty Step')).toBeLessThanOrEqual(3);
});

test('a spell cast on the page follows SRD 5.2', async ({ page, startFight }) => {
  const fight = await startFight('Brown Bear', data().caster);
  // Some battlefields start with a pillar between the two, which blocks spells, so let the bear come close
  await fight.endTurnsUntil(async () => {
    const [one, other] = (await fight.session()).participants;
    return Math.max(Math.abs(one.position_x - other.position_x), Math.abs(one.position_y - other.position_y)) <= 10;
  });
  await page.getByRole('button', { name: /Spellbook/ }).first().click();
  await page.getByRole('button', { name: /Chromatic Orb/ }).first().click();
  const castButton = page.getByRole('button', { name: 'Cast Chromatic Orb' });
  await expect(castButton).toBeEnabled();
  // Websites from before the SRD 5.2 spells have no choice of damage type, and cast it as acid
  const damageType = page.getByLabel('Damage type');
  const chosen = (await damageType.count()) ? 'cold' : 'acid';
  if (chosen === 'cold') await damageType.selectOption('cold');
  await castButton.click();
  let cast: Action | undefined;
  await expect.poll(async () => {
    cast = (await fight.actions()).find((action) => /Chromatic Orb/.test(`${action.attack_name} ${action.description}`));
    return !!cast;
  }).toBeTruthy();
  // The dice are real: +7 can miss the bear's Armor Class of 11, or 13 behind half cover
  expect(cast!.description).toMatch(/vs AC (11|13) - (MISS|HIT|CRITICAL HIT)/);
  if (/ - MISS/.test(cast!.description)) {
    expect(cast!.damage_amount).toBeNull();
    // Those older websites don't show misses either
    if (chosen === 'cold') await expect(page.getByText(/miss/i).first()).toBeVisible();
  } else {
    expect(cast!.description).toContain(chosen);
    expect(cast!.damage_amount).toBeGreaterThanOrEqual(3); // 3d8, or twice that with a critical hit
    expect(cast!.damage_amount).toBeLessThanOrEqual(48);
  }
});

test('a Moonbeam stays, burns the bear each turn, and is moved without another slot', async ({ page, startFight }) => {
  // Its 42 hit points outlast two beams of 2d10
  const fight = await startFight('Polar Bear', data().moonCaster);
  const bear = async () => (await fight.session()).participants.find((p: { id: number }) => p.id !== fight.hero);
  await fight.letMonsterComeClose();
  const slotsUsed = async () => (await fight.heroState()).character.stats.expended_spell_slots?.['2'] ?? 0;
  const before = await slotsUsed();
  const castMoonbeam = async () => {
    const casts = async () => (await fight.actions()).filter((a) => a.attack_name === 'Moonbeam').length;
    const earlier = await casts();
    await page.getByRole('button', { name: /Spellbook/ }).first().click();
    await page.getByRole('button', { name: /Moonbeam/ }).first().click();
    await expect(page.getByRole('button', { name: /Confirm Cast|Click a square/ })).toBeVisible();
    // Aim by clicking the bear's token, which holds the first word of its name
    const token = page.getByText('Polar', { exact: true }).locator('xpath=../../..');
    await token.hover();
    await token.click();
    await expect.poll(casts).toBeGreaterThan(earlier);
  };
  await castMoonbeam();
  // It hurts at once, even after a successful save
  expect((await bear()).current_hp).toBeLessThan((await bear()).max_hp);
  expect(await slotsUsed()).toBe(before + 1);
  await fight.endTurnsUntil(async () => (await fight.actions()).some((a) => /(is in|enters) Moonbeam/.test(a.description)), 1);
  await castMoonbeam();
  expect(await slotsUsed()).toBe(before + 1);
});

test('Heat Metal burns again as a Bonus Action, without another slot', async ({ page, startFight }) => {
  const fight = await startFight('Ogre', data().metalCaster);
  await fight.letMonsterComeClose();
  const slotsUsed = async () => (await fight.heroState()).character.stats.expended_spell_slots?.['2'] ?? 0;
  const before = await slotsUsed();
  const casts = async () => (await fight.actions()).filter((a) => a.attack_name === 'Heat Metal').length;
  const castHeatMetal = async () => {
    const earlier = await casts();
    await page.getByRole('button', { name: /Spellbook/ }).first().click();
    await page.getByRole('button', { name: /Heat Metal/ }).first().click();
    await page.getByRole('button', { name: 'Cast Heat Metal' }).click();
    await expect.poll(casts).toBeGreaterThan(earlier);
  };
  await castHeatMetal();
  expect((await fight.heroState()).action_used).toBe(true);
  expect(await slotsUsed()).toBe(before + 1);
  await fight.endTurn();
  await castHeatMetal();
  const hero = await fight.heroState();
  expect([hero.action_used, hero.bonus_action_used]).toEqual([false, true]);
  expect(await slotsUsed()).toBe(before + 1);
});

test('animated objects attack together on one Bonus Action', async ({ page, startFight }) => {
  const fight = await startFight('Ogre', data().objectCaster);
  await fight.letMonsterComeClose();
  await page.getByRole('button', { name: /Spellbook/ }).first().click();
  await page.getByRole('button', { name: /Animate Objects/ }).first().click();
  await page.getByRole('button', { name: 'Cast Animate Objects' }).click();
  const objects = async () => (await fight.session()).participants.filter((p: { name: string }) => /Animated Object/.test(p.name)).length;
  await expect.poll(objects).toBe(4); // Intelligence +4
  await page.getByRole('button', { name: 'Strike', exact: true }).first().click();
  await expect.poll(async () => (await fight.actions()).filter((a) => a.attack_name === 'Slam').length).toBe(4);
  const hero = await fight.heroState();
  expect([hero.action_used, hero.bonus_action_used]).toEqual([true, true]);
});

test('fire does nothing to a Fire Elemental', async ({ page, startFight }) => {
  const fight = await startFight('Fire Elemental', data().caster);
  const bolts = async () => (await fight.actions()).filter((action) => action.attack_name === 'Fire Bolt');
  const elemental = async () => (await fight.session()).participants.find((p: { id: number }) => p.id !== fight.hero);
  const { current_hp } = await elemental();
  // It has to come close first: some battlefields start with a pillar in between, and the bolt can miss
  for (let turn = 1; turn <= 10; turn++) {
    await fight.endTurn();
    await page.getByRole('button', { name: /Spellbook/ }).first().click();
    await page.getByRole('button', { name: /Fire Bolt/ }).first().click();
    await page.getByRole('button', { name: 'Cast Fire Bolt' }).click();
    await expect.poll(async () => (await bolts()).length).toBe(turn);
    const bolt = (await bolts()).at(-1)!;
    if (/HIT/.test(bolt.description)) {
      expect(bolt.description).toContain('IMMUNE to fire!');
      expect(bolt.damage_amount).toBe(0);
      expect((await elemental()).current_hp).toBe(current_hp);
      return;
    }
  }
  throw new Error('No Fire Bolt hit');
});

test('a druid keeps their hit points in Wild Shape, and can change back', async ({ page, startFight }) => {
  const fight = await startFight('Zombie', data().druid);
  const openFeatures = () => page.getByRole('button', { name: /Features/ }).first().click();
  await openFeatures();
  await page.getByRole('button', { name: 'Transform' }).click();
  await expect.poll(async () => (await fight.heroState()).armor_class).toBe(13);
  expect((await fight.heroState()).max_hp).toBe(5000);
  await fight.endTurn();
  await openFeatures();
  await page.getByRole('button', { name: 'Revert Form' }).click();
  await expect.poll(async () => (await fight.heroState()).armor_class).toBe(10);
  expect((await fight.heroState()).current_hp).toBeGreaterThan(4900);
});

test('a rogue dodges uncannily, takes aim and trips their enemy', async ({ page, startFight }) => {
  const fight = await startFight('Ogre', data().rogue);
  await fight.endTurnsUntil(async () => (await fight.actions()).some((a) => /uses Uncanny Dodge/.test(a.description)));

  const openFeatures = () => page.getByRole('button', { name: /Features/ }).first().click();
  await openFeatures();
  // Websites from before these features have no button for them
  if (!(await page.getByText('✨ Steady Aim').count())) return;
  await page.getByRole('button', { name: 'Use (bonus action)' }).click();
  await expect.poll(async () => (await fight.heroState()).bonus_action_used).toBe(true);
  await page.getByRole('button', { name: /Arsenal/ }).first().click();
  await page.getByRole('button', { name: /^Trip/ }).click();
  await page.getByRole('button', { name: /Shortsword/ }).first().click();
  const attack = async () => (await fight.actions()).find((a) => /Shortsword/.test(a.attack_name));
  await expect.poll(async () => !!(await attack())).toBeTruthy();
  const { description, hit } = (await attack())!;
  expect(description).toContain('Steady Aim');
  if (hit) expect(description).toMatch(/Trip: (made|failed) the DEX save/i); // a miss trips nobody
});

test('a monk starts and ends the vibrations of a Quivering Palm', async ({ page, startFight }) => {
  const fight = await startFight('Ogre', data().monk);
  // Let the ogre come close
  await fight.endTurnsUntil(async () => {
    const [one, other] = (await fight.session()).participants;
    return Math.max(Math.abs(one.position_x - other.position_x), Math.abs(one.position_y - other.position_y)) <= 5;
  });
  const said = async (text: RegExp) => (await fight.actions()).some((a) => text.test(a.description));
  const openFeatures = () => page.getByRole('button', { name: /Features/ }).first().click();

  await openFeatures();
  expect((await fight.heroState()).class_actions.map((a: { name: string }) => a.name)).toContain('Quivering Palm');
  // Websites from before class features have no buttons for them
  if (!(await page.getByText('✨ Quivering Palm').count())) return;
  for (let turn = 0; turn < 6 && !(await said(/vibrations start/)); turn++) {
    if (turn) {
      await fight.endTurn();
      await openFeatures();
    }
    await page.getByRole('button', { name: 'Prepare' }).click();
    await expect.poll(async () => (await fight.heroState()).feature_uses.quivering_palm_ready).toBe(true);
    await page.getByRole('button', { name: /Arsenal/ }).first().click();
    await page.getByRole('button', { name: /Unarmed Strike/ }).first().click();
    await expect.poll(async () => (await fight.heroState()).attacks_remaining).toBeLessThan(2);
  }
  expect(await said(/vibrations start/)).toBe(true);

  await fight.endTurn();
  await openFeatures();
  await page.getByRole('button', { name: 'Release' }).click();
  await expect.poll(() => said(/ends the vibrations of Quivering Palm in Ogre/)).toBe(true);
});

test('potions are drunk from the inventory with a Bonus Action', async ({ page, startFight }) => {
  const fight = await startFight('Brown Bear', data().drinker);
  const drink = async (potion: string) => {
    await page.getByRole('button', { name: /Consumables/ }).click();
    await page.getByRole('button', { name: `Drink ${potion}` }).click();
  };
  await page.getByRole('button', { name: /Consumables \(3\)/ }).click();
  await expect(page.getByText('Strength 29', { exact: true })).toBeVisible();
  await expect(page.getByText('Potion of Climbing')).toHaveCount(0); // does nothing in a fight
  await page.getByRole('button', { name: /Consumables \(3\)/ }).click();

  await drink('Potion of Giant Strength (Storm)');
  await expect(page.getByText('now has a Strength of 29').first()).toBeVisible();
  let hero = await fight.heroState();
  expect(hero.bonus_action_used).toBe(true);
  expect(hero.action_used).toBe(false);
  expect(hero.character.stats.strength_modifier).toBe(9);
  await page.getByRole('button', { name: /Consumables \(2\)/ }).click();
  await expect(page.getByRole('button', { name: 'Drink Potion of Healing' })).toBeDisabled();

  await fight.endTurn();
  await page.keyboard.press('Escape');
  await page.reload();
  await drink('Potion of Gaseous Form');
  await expect.poll(async () => (await fight.heroState()).is_gaseous).toBe(true);
  await fight.endTurn();
  await page.getByRole('button', { name: /End mist form/ }).click();
  await expect.poll(async () => (await fight.heroState()).is_gaseous).toBe(false);
});

test('a Flame Tongue burns once it is lit, and a ring resists the chosen damage', async ({ page, startFight }) => {
  const { token, swordsman } = data();
  await page.addInitScript((value) => localStorage.setItem('token', value), token);
  await page.goto(`/characters/${swordsman}`);
  await page.getByRole('button', { name: /Inventory/ }).or(page.getByRole('tab', { name: /Inventory/ })).first().click();
  await page.getByText('Choose a damage type').first().click();
  await page.getByLabel('Protects against').selectOption('fire');
  await expect(page.getByText('now protects against fire')).toBeVisible();

  const fight = await startFight('Ogre', swordsman);
  await fight.letMonsterComeClose();
  await page.getByRole('button', { name: /Light blade/ }).click();
  await expect(page.getByRole('button', { name: /Put out flames/ })).toBeDisabled(); // that takes a Bonus Action too
  const burned = async () => (await fight.actions()).some((a) => /Flame Tongue \(\+\d+\)/.test(a.description));
  const swings = async () => (await fight.actions()).filter((a) => /^Flame Tongue/.test(a.attack_name)).length;
  for (let turn = 0; turn < 8 && !(await burned()); turn++) {
    if (turn) await fight.endTurn();
    const before = await swings();
    await page.getByRole('button', { name: /Strike Flame Tongue/ }).click();
    await expect.poll(swings).toBeGreaterThan(before);
  }
  expect(await burned()).toBe(true);
});

test('a fighter casts Fireball from a wand, and paralyzes with another', async ({ page, startFight }) => {
  const fight = await startFight('Ogre', data().wandBearer);
  await fight.letMonsterComeClose();
  await page.getByRole('button', { name: /Spellbook/ }).first().click();
  const wand = page.getByRole('region', { name: 'Wand of Fireballs' });
  await expect(wand).toContainText('7 / 7 charges');
  await wand.getByRole('button', { name: /Fireball/ }).click();
  await page.getByRole('button', { name: /Level 4 2 charges/ }).click();
  await page.getByRole('button', { name: /Aim SPHERE/ }).click();
  const ogre = page.getByText('Ogre', { exact: true }).last().locator('xpath=../../..');  // the token on the grid
  await ogre.hover();
  await ogre.click();
  const fireball = async () => (await fight.actions()).some((a) => a.attack_name === 'Fireball' && /DC 15/.test(a.description));
  await expect.poll(fireball).toBe(true);
  expect((await fight.heroState()).item_spells[0].charges).toBe(5);

  await fight.endTurn();
  await ogre.click();
  await page.getByRole('button', { name: /Paralyze/ }).click();
  await expect.poll(async () => (await fight.actions()).some((a) => /aims their Wand of Paralysis: Ogre/.test(a.description))).toBe(true);
  await expect(page.getByRole('button', { name: /Paralyze.*6\/7/ })).toBeDisabled();  // the action is used
});

test('a wizard reads a scroll, and throws fire and a net', async ({ page, startFight }) => {
  const fight = await startFight('Ogre', data().alchemist);
  await fight.letMonsterComeClose();
  const ogre = page.getByText('Ogre', { exact: true }).last().locator('xpath=../../..');  // the token on the grid
  await page.getByRole('button', { name: /Spellbook/ }).first().click();
  const { scrolls } = (await fight.heroState()).item_spells[0];
  await page.getByRole('region', { name: 'Spell Scroll (Level 3)' }).getByRole('button', { name: /Fireball \d scrolls/ }).click();
  await expect(page.getByText('Casting it uses up the scroll.')).toBeVisible();
  await page.getByRole('button', { name: /Aim SPHERE/ }).click();
  await ogre.hover();
  await ogre.click();
  const logged = (text: RegExp) => async () => (await fight.actions()).some((a) => text.test(a.description));
  await expect.poll(logged(/DC 15/)).toBe(true);
  expect((await fight.heroState()).item_spells[0].scrolls).toBe(scrolls - 1);

  for (const [name, text] of [["Alchemist's Fire", /throws a flask of Alchemist's Fire at Ogre/], ['Net', /throws a net at Ogre/]] as const) {
    await fight.endTurn();
    await page.getByRole('button', { name: /Consumables/ }).click();
    await page.getByRole('button', { name: `Throw ${name}` }).click();
    await expect.poll(logged(text)).toBe(true);
  }
});

test('the Gauntlet gives a full rest after the third wave, and a boon for the fourth', async ({ page, playwright }) => {
  const { championToken, gauntlet } = data();
  const api = await playwright.request.newContext({ extraHTTPHeaders: { Authorization: `Bearer ${championToken}` } });
  const run = async () => (await api.get(`http://localhost:8000/api/gauntlet/${gauntlet.run}/`)).json();
  await page.addInitScript((value) => localStorage.setItem('token', value), championToken);
  await page.goto(`/combat/${gauntlet.session}?gauntletRunId=${gauntlet.run}`);

  await page.getByRole('heading', { name: 'Tactical Boon' }).click();
  // Websites from before the loot show none
  const loot = page.getByRole('region', { name: 'Loot and equipment' });
  const chosen: string[] = [];
  if (await loot.count()) {
    for (const hero of ['Gwen', 'Gil']) {
      const offers = page.getByRole('list', { name: `Loot for ${hero}` });
      const take = offers.getByRole('button', { name: /^Take / }).first();
      chosen.push((await take.getAttribute('aria-label'))!.replace(/^Take (.*) for \w+$/, '$1'));
      await take.click();
      await expect(offers).toHaveCount(0);
    }
    const gear = (await run()).snapshot_heroes.map((hero: { gear: { name: string }[] }) => hero.gear.map((item) => item.name));
    chosen.forEach((name, i) => expect(gear[i]).toContain(name));
    expect(gear[0]).toContain('Quarterstaff');
  }
  const rested = (await run()).snapshot_heroes;
  for (const hero of rested) {
    // An Amulet of Health adds hit points
    expect(hero).toMatchObject({ is_alive: true, current_hp: hero.max_hp, hit_dice_remaining: 5 });
    expect(hero.max_hp).toBeGreaterThanOrEqual(30);
  }
  await page.getByRole('combobox').last().selectOption('speed_boost');
  await page.getByRole('button', { name: 'Confirm Respite Choice' }).click();
  await page.getByRole('button', { name: 'Summon Wave 4' }).click();
  await expect(page).not.toHaveURL(new RegExp(`/combat/${gauntlet.session}\\?`));
  const { current_wave, current_combat_session_id: session } = await run();
  expect(current_wave).toBe(4);
  await expect(page.getByRole('button', { name: /End Turn/ }).first()).toBeVisible();

  const { participants } = await (await api.get(`${SESSIONS}${session}/`)).json();
  const heroes = participants.filter((p: { participant_type: string }) => p.participant_type === 'character');
  expect(heroes.map((p: { current_hp: number }) => p.current_hp)).toEqual(rested.map((hero: { max_hp: number }) => hero.max_hp));
  await api.dispose();
});

test('the setup page suggests a fight, rates it and starts it', async ({ page, playwright }) => {
  const { token, heroes, monsters } = data();
  const api = await playwright.request.newContext({ extraHTTPHeaders: { Authorization: `Bearer ${token}` } });
  const created = await api.post(`${SESSIONS}practice_mode/`, {
    data: { name: 'Suggested', character_ids: [heroes[0]], enemies: [{ enemy_id: monsters.Zombie, name: 'Zombie' }] },
  });
  expect(created.status()).toBe(201);
  const { id } = (await created.json()).session;
  const session = async () => (await api.get(`${SESSIONS}${id}/`)).json();

  await page.addInitScript((value) => localStorage.setItem('token', value), token);
  await page.goto(`/combat/${id}/setup`);
  await expect(page.getByRole('heading', { name: 'Encounter Roster' })).toBeVisible();
  // Websites from before the encounter calculator
  if (!(await page.getByRole('heading', { name: 'Suggest an Encounter' }).count())) return;

  const suggestions = page.getByRole('list', { name: 'Suggested encounters' }).getByRole('listitem');
  const meter = page.getByRole('status', { name: 'Encounter difficulty' });
  await expect(meter).toContainText('Difficulty: Trivial');
  await page.getByRole('button', { name: 'High', exact: true }).click();
  await page.getByRole('button', { name: 'Suggest fights' }).click();
  await suggestions.first().getByRole('button', { name: 'Replace enemies' }).click();
  await expect(meter).toContainText('Difficulty: High');

  // Another choice takes the place of the first
  await page.getByRole('button', { name: 'Low', exact: true }).click();
  await expect(suggestions).toHaveCount(0);
  await page.getByLabel('Style').selectOption('group');
  await page.getByRole('button', { name: 'Suggest fights' }).click();
  await suggestions.first().getByRole('button', { name: 'Replace enemies' }).click();
  await expect(meter).toContainText('Difficulty: Low');
  const enemies = (await session()).participants.filter((p: { participant_type: string }) => p.participant_type === 'enemy');
  // Websites from before the monster cards in the roster show the names as plain text
  const rosterName = page.getByRole('button', { name: enemies[0].name, exact: true });
  if (await rosterName.count()) {
    await rosterName.first().hover();
    await expect(page.getByRole('dialog', { name: `About ${enemies[0].name}` })).toContainText(/AC \d+ · HP \d+/);
    await page.mouse.move(0, 0);
  }
  expect(enemies).toHaveLength(2);

  await page.getByRole('button', { name: /Begin Combat/i }).click();
  await expect.poll(async () => (await session()).status).toBe('active');
  await api.dispose();
});

test('a plan is saved, opened again and becomes a fight', async ({ page, playwright }) => {
  const { plannerToken: token } = data();
  const api = await playwright.request.newContext({ extraHTTPHeaders: { Authorization: `Bearer ${token}` } });
  await page.addInitScript((value) => localStorage.setItem('token', value), token);
  // Websites from before the planner
  if ((await page.goto('/planner'))?.status() === 404) return;

  await page.getByRole('button', { name: /Valeros/ }).click();
  await page.getByLabel('Add a hero by level:').selectOption('5');
  await page.getByRole('button', { name: 'Add hero' }).click();
  await page.getByLabel('Style').selectOption('group');
  await page.getByRole('button', { name: 'Suggest fights' }).click();
  await page.getByRole('button', { name: 'Add to plan' }).first().click();
  await expect(page.getByRole('status', { name: 'Encounter difficulty' })).toContainText('Difficulty: Moderate');
  const monsters = await page.getByRole('list', { name: 'Monsters in this plan' }).innerText();
  await page.getByLabel('Name').fill('Bridge ambush');
  await page.getByRole('button', { name: 'Save plan' }).click();
  await expect(page.getByText('"Bridge ambush" is saved.')).toBeVisible();

  await page.getByRole('button', { name: 'New plan' }).click();
  await expect(page.getByText('No monsters yet.')).toBeVisible();
  await page.getByRole('button', { name: 'Open Bridge ambush' }).click();
  await expect.poll(() => page.getByRole('list', { name: 'Monsters in this plan' }).innerText()).toBe(monsters);

  // Websites from before the simulation don't have the button
  const simulate = page.getByRole('button', { name: 'Simulate this fight' });
  if (await simulate.count()) {
    await simulate.click();
    const result = page.getByRole('region', { name: 'Fight simulation' });
    await expect(result).toContainText(/The party wins about \d+% of the time/);
    const heroes = result.getByRole('table', { name: 'Heroes', exact: true });
    await expect(heroes.getByRole('row', { name: /Valeros/ })).toBeVisible();
    await expect(heroes.getByRole('row', { name: /Fighter/ })).toBeVisible();
  }

  await page.getByRole('button', { name: 'Set up this fight' }).click();
  await expect(page.getByRole('heading', { name: 'Encounter Roster' })).toBeVisible();
  const id = page.url().match(/combat\/(\d+)\/setup/)![1];
  const session = await (await api.get(`${SESSIONS}${id}/`)).json();
  const kinds = session.participants.map((p: { participant_type: string }) => p.participant_type);
  expect(kinds.filter((kind: string) => kind === 'character')).toHaveLength(1);
  expect(kinds.filter((kind: string) => kind === 'enemy').length).toBeGreaterThan(1);
  await api.dispose();
});

test('an item is found on the items page, given to a hero and equipped', async ({ page }) => {
  const { plannerToken: token } = data();
  await page.addInitScript((value) => localStorage.setItem('token', value), token);
  // Websites from before the items page
  if ((await page.goto('/items'))?.status() === 404) return;

  await page.getByLabel('Search').fill('longsword +2');
  await page.getByRole('button', { name: /^Weapon \+2/ }).click();
  const item = page.getByRole('dialog');
  await expect(item.getByRole('heading', { name: 'Longsword +2' })).toBeVisible();
  await expect(item.getByText('+2 to attacks and damage')).toBeVisible();
  await item.getByLabel('Give it to').selectOption({ label: 'Valeros' });
  await item.getByRole('button', { name: 'Add to inventory' }).click();
  await expect(page.getByText("Added Longsword +2 to Valeros's inventory")).toBeVisible();
  await page.keyboard.press('Escape');

  await page.goto('/characters');
  await page.getByText('Valeros').first().click();
  await page.getByRole('button', { name: 'Inventory' }).click();
  await page.getByRole('button', { name: 'Longsword +2', exact: true }).hover();
  await expect(page.getByRole('dialog', { name: 'About Longsword +2' })).toContainText('+2 to attacks and damage');
  await page.getByRole('button', { name: 'Equip', exact: true }).last().click();
  await expect(page.getByText('Equipped Longsword +2 in main_hand')).toBeVisible();
});
