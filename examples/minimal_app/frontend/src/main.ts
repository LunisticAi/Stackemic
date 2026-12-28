import { ItemStack } from 'stackemic';

const form = document.querySelector<HTMLFormElement>('#create-form')!;
const nameInput = document.querySelector<HTMLInputElement>('#name-input')!;
const status = document.querySelector<HTMLParagraphElement>('#status')!;
const itemsList = document.querySelector<HTMLUListElement>('#items')!;

async function loadItems(): Promise<void> {
  const items = await ItemStack.get();
  itemsList.replaceChildren(
    ...items.map((item) => {
      const row = document.createElement('li');
      row.textContent = `${item.id}: ${item.name}`;
      return row;
    }),
  );
  status.textContent = items.length ? `${items.length} item(s)` : 'No items yet';
}

async function run(action: () => Promise<void>): Promise<void> {
  status.textContent = 'Loading…';
  try {
    await action();
  } catch (error) {
    status.textContent = error instanceof Error ? error.message : 'Request failed';
  }
}

form.addEventListener('submit', (event) => {
  event.preventDefault();
  const name = nameInput.value.trim();
  if (!name) return;
  void run(async () => {
    await ItemStack.post({ name });
    form.reset();
    await loadItems();
  });
});

void run(loadItems);
