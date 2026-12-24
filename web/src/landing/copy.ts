/**
 * Every word of the landing page, in one place.
 *
 * The rule for this file: a headline may say where Kosha is going; every
 * sentence under it must be true of the code today. When a feature changes,
 * change its sentence here.
 */
import { APP_NAME } from '../constants';

export const HERO = {
  /** Two lines; the second is the one the page marks. */
  headline: ['Your bookmarks, organised', 'the way you would have.'],
  sub: `${APP_NAME} reads every post, picture and video you save on X and LinkedIn and files it into categories you approve. Then find any of it by word, by meaning or by asking.`,
  primary: 'Try the demo',
  secondary: 'Self-host it',
  reassure: 'Free and open source. It runs on your server, and your posts stay there.',
  demoCaption: 'A sample library of 12 invented posts, searched in your browser. Meaning is imitated here with a short word list per post; the real search uses embeddings.',
};

/** The three things only Kosha does together; each becomes a section. */
export const PILLARS = [
  {
    id: 'organise',
    kicker: 'Organise',
    title: 'Sorted as if you had sat down and done it',
    lead: 'You tell Kosha what you are collecting for. Your agent proposes a category tree, checks each post against each category with a yes/no question, and files the ones it is sure of.',
    points: [
      'Categories nest without a depth limit. A post sits in one, or in two when it truly belongs to both, and facets such as its format cut across them.',
      'A new arrangement is tried beside your library, never in it. You see what would move, take out the few posts you disagree with, and switch over or back in one step.',
      'Every category carries a one-sentence definition, so the next thousand bookmarks are judged by the same rule.',
    ],
    status: 'In progress: learning your goals from how you correct it. Today you state them, or your agent does.',
  },
  {
    id: 'search',
    kicker: 'Search',
    title: 'Four ways to search, in one bar',
    lead: 'Each is good at something the others miss. Kosha narrows with qualifiers, ranks by words and meaning together, then checks and answers from what is left.',
    points: [
      'Qualifiers narrow first, as in Gmail: author, category, media, date, language, likes, domain.',
      'Keyword and meaning are ranked together, so a post turns up even when it uses other words than you typed.',
      'A yes/no check reads every result and keeps the ones that really are about your question.',
      'Ask answers in sentences, cites the post behind each one, and shows how it searched and what it cost.',
    ],
  },
  {
    id: 'agents',
    kicker: 'Agents',
    title: 'Built for an\u00a0agent to operate',
    lead: 'One MCP tool takes a pipeline, the way a shell takes a pipe. The work happens on the server; the agent reads counts and the few fields it asks for.',
    points: [
      'Search, judge, group, count and file in one call. The agent never has to read your whole library to work on it.',
      'Writes are guarded: up to 25 items apply at once, larger ones return a sample and wait for a confirmation, and every batch can be undone.',
      'Claude Code connects with one command. Any other MCP client works the same way.',
    ],
  },
];

export const MEDIA = {
  title: 'It reads the pictures and watches the videos',
  lead: 'Most saved posts say little in their text. The point is in the screenshot or the clip.',
  points: [
    'Each picture gets a short description; each video gets a transcript and a summary of what it shows.',
    'That text is searched, summarised and used for filing like the post itself.',
    'Posts in other languages are shown in English, except the languages you choose to keep.',
  ],
  cost: 'Measured on a library of 6,500 pictures and videos: $2.30 in model calls.',
};

export const CAPTURE = {
  title: 'Save the way you already do',
  points: ['A Chrome extension copies your X bookmarks and LinkedIn saved posts while you look at them.', 'Backfill scrolls through years of old bookmarks for you, slowly.', 'Import a Raindrop export, a browser bookmarks file or any CSV of links.'],
};

export const KEYBOARD = {
  title: 'Hands on the keyboard',
  points: ['Move, file, select and archive without reaching for the mouse.', 'The command palette runs any action by name.', 'Every key can be changed in Settings.'],
};

export const OWNERSHIP = {
  title: 'Your data stays yours',
  points: ['Export everything, or any search, as CSV, bookmarks HTML or JSON whenever you like.', `Nothing leaves your server except the AI calls you choose to turn on. With no keys set, ${APP_NAME} talks to nobody.`],
};

/**
 * Kosha beside the four products people compare it with. Taken from each
 * product's public pages on 2 December 2026; "Not listed" means their
 * pages do not mention it, not that it is missing.
 */
export const COMPARE = {
  title: 'How it compares',
  note: 'From each product’s public pages, 2 December 2026. They change; check before you decide.',
  columns: [APP_NAME, 'Karakeep', 'Raindrop', 'Dewey', 'Tweetsmash'],
  rows: [
    ['Made for', 'X bookmarks and LinkedIn saves', 'Links, notes, images, PDFs', 'Web bookmarks', 'Bookmarks from nine social sites', 'X bookmarks'],
    ['Self-hosted, open source', 'Yes (MIT)', 'Yes (AGPL)', 'Hosted; apps are open source', 'Hosted', 'Hosted'],
    ['Price', 'Free; you pay your own AI calls', 'Free self-hosted; paid cloud', 'Free; paid Pro', 'Free basic plan; from $7.50 a month', 'Free import; from $7 a month'],
    ['Search', 'Qualifiers, keyword and meaning together, plus yes/no checks', 'Keyword, hybrid and meaning', 'Keyword; full text on Pro', 'Keyword', 'Full text, AI chat'],
    ['Structure', 'A category tree of any depth, plus facets', 'Tags and nested lists', 'Nested collections, tags', 'Folders, tags', 'Labels, folders'],
    ['Organising done for you', 'An agent builds the tree and files posts; you approve what changes', 'AI tags each bookmark as it is saved', 'AI assistant', 'Bulk AI tagging from your keywords, shown before it applies', 'AI topics and smart recipes'],
    ['Text from pictures and video', 'Descriptions, transcripts and video summaries', 'Text in images (OCR)', 'YouTube transcripts on Pro', 'Not listed', 'Not listed'],
    ['MCP server for agents', 'Yes: one tool that runs pipelines', 'Yes, with a CLI', 'Yes', 'Not listed', 'Yes, on the yearly plan'],
    ['Apps', 'Chrome extension; the web app works on a phone', 'iOS, Android, three browsers', 'Every platform', 'Browser extension', 'Chrome extension'],
  ],
};
